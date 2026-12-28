"""Both adapters implement execute(run, manifest) -> result. No infrastructure creation."""

import time
from pathlib import Path

from model import COLUMNS, EXPECTED, LIMIT, NUMERIC, check_run, digest

SQL = (Path(__file__).parent / "investigate.sql").read_text().strip()


def physical(run, table):
    check_run(run)
    if table not in COLUMNS:
        raise ValueError("Unexpected table")
    return "t_" + run + "_" + table


def query(run):
    check_run(run)
    ref = {t: physical(run, t) for t in COLUMNS}
    # Include physical row counts so a successful query cannot mask partial loads.
    counts = ", ".join(f"(SELECT COUNT(*) FROM {ref[t]}) AS n_{t}" for t in COLUMNS)
    return SQL.format(**ref).replace(" AS organizer_name", " AS organizer_name, " + counts)


def verify(row, counts):
    if len(row) != len(COLUMNS) + 2 or row[:2] != EXPECTED:
        raise ValueError("Unexpected solution")
    actual = {t: int(n) for t, n in zip(COLUMNS, row[2:], strict=True)}
    if actual != counts:
        raise ValueError("Warehouse row counts differ")
    return {"answer": row[:2], "verified_rows": actual, "correct": True}


class Athena:
    def __init__(self, session, bucket, database, workgroup):
        self.s3bucket = bucket
        self.db = database
        self.wg = workgroup
        self.client = session.client("athena")
        self.glue = session.client("glue")

    def register(self, run):
        check_run(run)
        for table, cols in COLUMNS.items():
            name = physical(run, table)
            sd = dict(
                Columns=[dict(Name=c, Type="bigint" if c in NUMERIC else "string") for c in cols],
                Location=f"s3://{self.s3bucket}/data/{run}/{table}/",
                InputFormat="org.apache.hadoop.mapred.TextInputFormat",
                OutputFormat="org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat",
                SerdeInfo=dict(
                    SerializationLibrary="org.apache.hadoop.hive.serde2.lazy.LazySimpleSerDe",
                    Parameters={"field.delim": "\t"},
                ),
            )
            spec = dict(
                Name=name,
                TableType="EXTERNAL_TABLE",
                Parameters={"EXTERNAL": "TRUE"},
                StorageDescriptor=sd,
                PartitionKeys=[],
            )
            try:
                self.glue.create_table(DatabaseName=self.db, TableInput=spec)
            except self.glue.exceptions.AlreadyExistsException:
                got = self.glue.get_table(DatabaseName=self.db, Name=name)["Table"][
                    "StorageDescriptor"
                ]
                if got["Location"] != sd["Location"] or got["Columns"] != sd["Columns"]:
                    raise ValueError("Unexpected existing table") from None

    def execute(self, run, manifest):
        check_run(run)
        t = time.perf_counter()
        self.register(run)
        register_ms = (time.perf_counter() - t) * 1000
        q = self.client.start_query_execution(
            QueryString=query(run),
            WorkGroup=self.wg,
            QueryExecutionContext={"Database": self.db, "Catalog": "AwsDataCatalog"},
            ClientRequestToken=digest((self.wg + "/" + run).encode()),
            ResultReuseConfiguration={"ResultReuseByAgeConfiguration": {"Enabled": False}},
        )["QueryExecutionId"]
        until = time.monotonic() + 100
        while True:
            info = self.client.get_query_execution(QueryExecutionId=q)["QueryExecution"]
            state = info["Status"]["State"]
            if state == "SUCCEEDED":
                break
            if state in ("FAILED", "CANCELLED"):
                raise RuntimeError("Athena " + state + " " + q)
            if time.monotonic() > until:
                self.client.stop_query_execution(QueryExecutionId=q)
                raise TimeoutError(q)
            time.sleep(0.4)
        stats = info["Statistics"]
        if stats["DataScannedInBytes"] > LIMIT or stats.get("ResultReuseInformation", {}).get(
            "ReusedPreviousResult"
        ):
            raise RuntimeError("Invalid trial")
        rows = self.client.get_query_results(QueryExecutionId=q, MaxResults=3)["ResultSet"]["Rows"]
        if len(rows) != 2:
            raise ValueError("Expected exactly one answer plus header")
        answer = verify([x.get("VarCharValue") for x in rows[1]["Data"]], manifest["counts"])
        return dict(
            answer,
            backend="athena",
            query_id=q,
            raw_athena_statistics=stats,
            result_reuse_enabled=False,
            registration_ms=register_ms,
            scanned_bytes=stats["DataScannedInBytes"],
            engine_ms=stats["EngineExecutionTimeInMillis"],
            queue_ms=stats.get("QueryQueueTimeInMillis"),
            query_ms=stats["TotalExecutionTimeInMillis"],
            planning_ms=stats.get("QueryPlanningTimeInMillis"),
            engine=info["EngineVersion"]["EffectiveEngineVersion"],
        )


class Redshift:
    """Deferred Redshift Data API adapter. Requires an independently approved workgroup."""

    def __init__(self, session, bucket, database, workgroup, *, approved=False):
        if not approved:
            raise PermissionError("Redshift deployment and use are deferred")
        import re

        if not re.fullmatch("[a-z0-9.-]{3,63}", bucket):
            raise ValueError("Unexpected bucket name")
        self.bucket, self.db, self.wg = bucket, database, workgroup
        self.client = session.client("redshift-data")

    @staticmethod
    def statements(run, bucket):
        check_run(run)
        sql = []
        for table, cols in COLUMNS.items():
            name = physical(run, table)
            schema = ", ".join(c + (" BIGINT" if c in NUMERIC else " VARCHAR(8192)") for c in cols)
            sql.append(f"CREATE TEMP TABLE {name} ({schema})")
            suffix = " GZIP" if "_gzip_" in run else ""
            sql.append(
                f"COPY {name} FROM 's3://{bucket}/data/{run}/{table}/' "
                "IAM_ROLE default DELIMITER AS '\\t'" + suffix
            )
        return sql + [query(run)]

    def execute(self, run, manifest):
        client = self.client
        job = client.batch_execute_statement(
            Database=self.db,
            WorkgroupName=self.wg,
            Sqls=self.statements(run, self.bucket),
            ClientToken=digest((self.wg + run + self.bucket).encode()),
        )["Id"]
        until = time.monotonic() + 180
        while True:
            info = client.describe_statement(Id=job)
            if info["Status"] == "FINISHED":
                break
            if info["Status"] in ("ABORTED", "FAILED"):
                raise RuntimeError("Redshift batch failed " + job)
            if time.monotonic() > until:
                client.cancel_statement(Id=job)
                raise TimeoutError(job)
            time.sleep(0.5)
        sub = info["SubStatements"]
        result = client.get_statement_result(Id=sub[-1]["Id"])
        if result["TotalNumRows"] != 1:
            raise ValueError("Expected one solution")
        answer = verify([next(iter(x.values())) for x in result["Records"][0]], manifest["counts"])
        return dict(
            answer,
            backend="redshift",
            query_id=job,
            query_ms=sub[-1]["Duration"] / 1e6,
            copy_ms=sum(x["Duration"] for x in sub[1:-1:2]) / 1e6,
            scanned_bytes=None,
        )
