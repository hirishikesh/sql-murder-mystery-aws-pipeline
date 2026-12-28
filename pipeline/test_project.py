"""Offline tests, including both Lambda handlers. No AWS network calls."""

import io
import json
import os
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from backends import Athena, Redshift, query, verify
from benchmark import log_report, matrix, plan
from model import COLUMNS, EXPECTED, LIMIT, SOURCE, digest, transform
from stack import code, template

RUN = "10k_plain_1"


class Tests(unittest.TestCase):
    def test_plan(self):
        session = MagicMock()
        state = dict(
            accountPlanType="FREE",
            accountPlanStatus="ACTIVE",
            accountPlanExpirationDate=datetime.now(timezone.utc) + timedelta(days=4),
            accountPlanRemainingCredits={"unit": "USD", "amount": 110},
        )
        session.client.return_value.get_account_plan_state.return_value = state
        self.assertEqual(plan(session)["remaining_usd"], 110)
        for key, value in [
            ("accountPlanType", "PAID"),
            ("accountPlanStatus", "EXPIRED"),
            ("accountPlanRemainingCredits", dict(unit="USD", amount=0)),
            ("accountPlanExpirationDate", datetime.now(timezone.utc)),
        ]:
            with patch.dict(state, {key: value}), self.assertRaises(PermissionError):
                plan(session)

    def test_redshift_deferred(self):
        with self.assertRaises(PermissionError):
            Redshift(None, "bucket", "db", "wg")
        sql = Redshift.statements("1m_gzip_3", "example")
        self.assertEqual(len(sql), 17)
        self.assertTrue(all("GZIP" in q for q in sql[1:-1:2]))
        self.assertNotIn("GZIP", " ".join(Redshift.statements(RUN, "example")))
        self.assertEqual(sql[-1], query("1m_gzip_3"))
        session = MagicMock()
        api = session.client.return_value
        api.batch_execute_statement.return_value = {"Id": "mock-job"}
        api.describe_statement.return_value = {
            "Status": "FINISHED",
            "SubStatements": [{"Id": str(i), "Duration": 1000000} for i in range(17)],
        }
        api.get_statement_result.return_value = {
            "TotalNumRows": 1,
            "Records": [[{"stringValue": v} for v in EXPECTED] + [{"longValue": 1}] * 8],
        }
        adapter = Redshift(session, "example", "db", "wg", approved=True)
        result = adapter.execute(RUN, {"counts": dict.fromkeys(SOURCE, 1)})
        self.assertEqual(result["copy_ms"], 8)
        self.assertEqual(result["backend"], "redshift")
        self.assertIsNone(result["scanned_bytes"])

    def test_matrix(self):
        self.assertEqual(len(set(matrix())), 24)
        for run in matrix():
            self.assertNotIn("{", query(run))
        for value in ["x", "../escape", "1m_gzip_4", "1m_gzip_1;"]:
            with self.assertRaises(ValueError):
                query(value)

    def test_missing_tables(self):
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("person.csv", "")
        with self.assertRaises(ValueError):
            transform(f.getvalue(), RUN, MagicMock())

    def test_warehouse_verification(self):
        with self.assertRaises(ValueError):
            verify(EXPECTED + ["1"] * 8, dict.fromkeys(COLUMNS, 2))
        with self.assertRaises(ValueError):
            verify(["other", "name"] + ["1"] * 8, dict.fromkeys(COLUMNS, 1))

    def test_limits(self):
        resources = template("a" * 16, {})["Resources"]
        self.assertNotIn("Redshift", json.dumps(resources))
        self.assertLess(len(json.dumps(resources)), 51200)
        cfg = resources["Workgroup"]["Properties"]["WorkGroupConfiguration"]
        self.assertTrue(cfg["EnforceWorkGroupConfiguration"])
        self.assertEqual(cfg["BytesScannedCutoffPerQuery"], LIMIT)
        for k in ("Processed", "Raw"):
            self.assertTrue(
                all(resources[k]["Properties"]["PublicAccessBlockConfiguration"].values())
            )

    def test_log(self):
        msg = "REPORT RequestId: mock\tDuration: 12.5 ms\tBilled Duration: 45 ms\tMemory Size: 512 MB\tMax Memory Used: 92 MB\tInit Duration: 32.3 ms"
        self.assertEqual(
            log_report(msg), {"duration_ms": 12.5, "billed_ms": 45, "peak_mb": 92, "init_ms": 32.3}
        )

    def test_athena_failure(self):
        session = MagicMock()
        api = session.client.return_value
        api.start_query_execution.return_value = {"QueryExecutionId": "mock"}
        api.get_query_execution.return_value = {"QueryExecution": {"Status": {"State": "FAILED"}}}
        with self.assertRaises(RuntimeError):
            Athena(session, "example", "db", "wg").execute(RUN, {})
        api.get_query_results.assert_not_called()

    def test_inline_package_and_duplicate_events(self):
        mod = {}
        exec(compile(code(), "index.py", "exec"), mod)
        raw = io.BytesIO()
        with zipfile.ZipFile(raw, "w") as z:
            for t, col in SOURCE.items():
                n = 9993 if t == "person" else 1
                z.writestr(
                    t + ".csv",
                    col.replace(" ", ",") + "\n" + (",".join(["1"] * len(col.split())) + "\n") * n,
                )
        objects = {("raw", "input/" + RUN + ".zip"): raw.getvalue()}
        s3 = MagicMock()
        s3.exceptions.ClientError = ClientError

        def put(Bucket, Key, Body, IfNoneMatch):
            self.assertEqual(IfNoneMatch, "*")
            if (Bucket, Key) in objects:
                raise ClientError(
                    {
                        "Error": {"Code": "PreconditionFailed"},
                        "ResponseMetadata": {"HTTPStatusCode": 412},
                    },
                    "PutObject",
                )
            objects[Bucket, Key] = Body

        s3.put_object.side_effect = put
        s3.get_object.side_effect = lambda Bucket, Key: {"Body": io.BytesIO(objects[Bucket, Key])}
        ctx = SimpleNamespace(aws_request_id="mock", memory_limit_in_mb=512)
        env = dict(
            RAW="raw",
            PROCESSED="done",
            BUNDLES=json.dumps({"10k": digest(raw.getvalue())}),
            DB="db",
            WG="wg",
            TOPIC="topic",
        )

        def event(b, key):
            return {
                "Records": [
                    {
                        "eventTime": "2026-01-01T00:00:00Z",
                        "s3": {
                            "bucket": {"name": b},
                            "object": {"key": key, "size": len(objects[b, key])},
                        },
                    }
                ]
            }

        sns = MagicMock()
        sns.publish.return_value = {"MessageId": "offline-test"}
        session = MagicMock()
        api = session.client.return_value
        api.start_query_execution.return_value = {"QueryExecutionId": "offline-test"}
        api.get_query_execution.return_value = {
            "QueryExecution": dict(
                Status={"State": "SUCCEEDED"},
                Statistics={
                    "DataScannedInBytes": 1,
                    "TotalExecutionTimeInMillis": 1,
                    "EngineExecutionTimeInMillis": 1,
                },
                EngineVersion={"EffectiveEngineVersion": "mock"},
            )
        }
        api.get_query_results.return_value = {
            "ResultSet": {
                "Rows": [
                    {},
                    {"Data": [{"VarCharValue": x} for x in EXPECTED + ["1"] * 7 + ["9993"]]},
                ]
            }
        }
        with (
            patch("boto3.client", side_effect=lambda s, **kw: s3 if s == "s3" else sns),
            patch("boto3.Session", return_value=session),
            patch.dict(os.environ, env),
        ):
            for stage, b, key in [
                ("transform", "raw", "input/" + RUN + ".zip"),
                ("analyze", "done", "ready/" + RUN + ".json"),
            ]:
                os.environ["STAGE"] = stage
                for _i in range(2):
                    mod["handler"](event(b, key), ctx)
        sns.publish.assert_called_once()
        api.start_query_execution.assert_called_once()
        self.assertEqual(api.create_table.call_count, 8)
        self.assertTrue(json.loads(objects["done", "metrics/" + RUN + ".json"])["correct"])


if __name__ == "__main__":
    unittest.main()
