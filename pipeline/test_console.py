"""Simulated console controller. All SDK calls are mocked and no trials are exported."""

import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from console import package
from report import verify_all
from stack import ROOT


class ControllerTests(unittest.TestCase):
    def test_sequential_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for label in ["original", "10k", "100k", "1m"]:
                (folder / (label + ".zip")).write_bytes(label.encode())
            t = package(folder, "b" * 16)
        self.assertLess(len(json.dumps(t)), 51200)
        r = t["Resources"]
        cfg = r["Driver"]["Properties"]
        env = cfg["Environment"]["Variables"]
        raw, dest = env["RAW"], env["PROCESSED"]
        ns = {}
        exec(compile(cfg["Code"]["ZipFile"], "index.py", "exec"), ns)
        api = MagicMock()
        api.get_work_group.return_value = {
            "WorkGroup": {"Configuration": r["Workgroup"]["Properties"]["WorkGroupConfiguration"]}
        }
        refs = json.loads((ROOT / "local-validation.json").read_text())
        storage = {}
        logs = []
        for size in ("original", "10k", "100k", "1m"):
            storage[raw, size + ".zip"] = size.encode()

        def put(Bucket, Key, Body, **kwargs):
            storage[Bucket, Key] = Body
            if not Key.startswith("input/"):
                return
            run = Key[6:-4]
            label, variant, _ = run.split("_")
            ref = next(
                data for data in refs if data["workload"] == label and data["variant"] == variant
            )
            m = dict(
                run=run,
                backend="athena",
                correct=True,
                sns_message_id="mock-" + run,
                query_id="mock-" + run,
                answer=["Jeremy Bowers", "Miranda Priestly"],
                input_rows=ref["rows"],
                hashes=ref["hashes"],
                counts=ref["table_rows"],
                verified_rows=ref["table_rows"],
                scanned_bytes=500,
            )
            m.update(query_ms=123,result_reuse_enabled=False,
                raw_athena_statistics=dict(DataScannedInBytes=500,TotalExecutionTimeInMillis=123,
                ResultReuseInformation={"ReusedPreviousResult":False}))
            for name in ["transform", "analysis"]:
                rid = name + run
                m[name] = dict(
                    request_id=rid,
                    memory_mb=512,
                    event_at=datetime.now(timezone.utc).isoformat(),
                    published_at=datetime.now(timezone.utc).timestamp() + 2,
                )
                logs.append(
                    {
                        "message": f"REPORT RequestId: {rid}\tDuration: 12 ms\tBilled Duration: 13 ms\tMax Memory Used: 72 MB"
                    }
                )
            storage[dest, "metrics/" + run + ".json"] = json.dumps(m).encode()

        api.put_object.side_effect = put
        api.get_object.side_effect = lambda Bucket, Key: {"Body": io.BytesIO(storage[Bucket, Key])}
        api.get_paginator.return_value.paginate.return_value = [{"events": logs}]
        ctx = SimpleNamespace(get_remaining_time_in_millis=lambda: 500000)
        with (
            patch.dict(os.environ, env),
            patch("boto3.client", return_value=api),
            patch("time.sleep"),
        ):
            for control in ["smoke.go", "matrix.go"]:
                event = {"Records": [{"s3": {"bucket": {"name": raw}, "object": {"key": control}}}]}
                ns["controller"](event, ctx)
        records = json.loads(storage[dest, "audit/athena.json"])
        verify_all(records)
        self.assertEqual(len(records), 24)
        with self.assertRaises(ValueError):
            verify_all(records[:-1])
        records[3]["correct"] = False
        with self.assertRaises(ValueError):
            verify_all(records)
