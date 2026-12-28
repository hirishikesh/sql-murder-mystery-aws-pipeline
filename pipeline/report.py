"""Verify the downloaded benchmark evidence and export anonymized Athena results."""

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

from benchmark import matrix, summary
from model import EXPECTED, LIMIT
from stack import ROOT


def verify_all(records):
    reference = json.loads((ROOT / "local-validation.json").read_text())
    checks = {(r["workload"], r["variant"]): r for r in reference}
    expected = set(matrix())
    if len(records) != 24 or {r["run"] for r in records} != expected:
        raise ValueError("Matrix missing or duplicated trials")
    for field in ["query_id", "sns_message_id"]:
        if len({r[field] for r in records if r[field]}) != len(records):
            raise ValueError("Missing or reused " + field)
    for r in records:
        label, method, _ = r["run"].split("_")
        ref = checks[label, method]
        stats = r["raw_athena_statistics"]
        if (r["result_reuse_enabled"] is not False
            or stats["ResultReuseInformation"]["ReusedPreviousResult"] is not False
            or stats["DataScannedInBytes"] != r["scanned_bytes"]
            or stats["TotalExecutionTimeInMillis"] != r["query_ms"]):
            raise ValueError("Unexpected reuse or statistic mismatch")
        if (
            r["answer"] != EXPECTED
            or r["backend"] != "athena"
            or r["correct"] is not True
            or r["counts"] != ref["table_rows"]
            or r["verified_rows"] != r["counts"]
            or r["hashes"] != ref["hashes"]
            or r["input_rows"] != ref["rows"]
            or not 0 < r["scanned_bytes"] <= LIMIT
            or not r["event_to_publish_ms"] > 0
        ):
            raise ValueError("Validation failed for " + r["run"])
        for stage in ["analysis", "transform"]:
            s = r[stage]
            if not (0 < s["peak_mb"] <= int(s["memory_mb"]) and s["billed_ms"] > 0):
                raise ValueError("Bad resource metrics")


def export(records, out):
    verify_all(records)
    out.mkdir(exist_ok=True, parents=True)
    rows = []
    for r in records:
        label, method, n = r["run"].split("_")
        row = dict(study="independent reconstruction", workload=label, variant=method, repeat=n)
        for key in [
            "backend",
            "engine",
            "run",
            "input_rows",
            "input_bytes",
            "output_bytes",
            "event_to_publish_ms",
            "client_observed_ms",
            "rows_per_s",
            "upload_ms",
            "transform_write_ms",
            "registration_ms",
            "scanned_bytes",
            "query_ms",
            "engine_ms",
            "planning_ms",
            "queue_ms",
            "correct",
        ]:
            row[key] = r[key]
        row["output_rows"] = sum(r["verified_rows"].values())
        row["reuse_enabled"] = r["result_reuse_enabled"]
        row["result_reused"] = r["raw_athena_statistics"]["ResultReuseInformation"]["ReusedPreviousResult"]
        row["service_pre_ms"] = r["raw_athena_statistics"].get("ServicePreProcessingTimeInMillis")
        row["service_post_ms"] = r["raw_athena_statistics"].get("ServiceProcessingTimeInMillis")
        row["s3_event_utc"] = r["transform"]["event_at"]
        row["estimated_billable_mb"] = max(10,math.ceil(r["scanned_bytes"]/1_000_000))
        row["athena_list_usd"] = row["estimated_billable_mb"] * 5 / 1_000_000
        row["pipeline_lambda_list_usd"] = sum(
            r[s]["gb_seconds"] * 0.0000166667 + 0.0000002 for s in ("transform","analysis")
        )
        row["sns_publish_accepted"] = bool(r["sns_message_id"])
        for stage in ["transform", "analysis"]:
            for k in [
                "cold",
                "elapsed_ms",
                "duration_ms",
                "peak_mb",
                "gb_seconds",
                "init_ms",
                "billed_ms",
                "memory_mb",
            ]:
                row[stage + "_" + k] = r[stage].get(k)
        rows.append(row)
    with (out / "athena-trials.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary(records, out / "athena-by-start.csv")
    comparison = []
    for size in ["original", "10k", "100k", "1m"]:
        for scope in ["all","matched_warm"]:
            pair = {(r["variant"],r["repeat"]):r for r in rows if r["workload"]==size}
            keep = [k for k in "123" if scope=="all" or all(
                not pair[v,k][stage+"_cold"] for v in ("plain","gzip") for stage in ("transform","analysis"))]
            if not keep:
                continue
            for metric in ["scanned_bytes","query_ms","event_to_publish_ms","rows_per_s",
                           "transform_write_ms","athena_list_usd","pipeline_lambda_list_usd"]:
                a,b = (statistics.median(pair[v,k][metric] for k in keep) for v in ["plain","gzip"])
                comparison.append(dict(workload=size,scope=scope,paired_trials=len(keep),
                    metric=metric,plain_median=a,gzip_median=b,gzip_change_pct=100*(b/a-1) if a else None))
    with (out/"compression.csv").open("w",newline="") as f:
        wr=csv.DictWriter(f,fieldnames=list(comparison[0]))
        wr.writeheader()
        wr.writerows(comparison)
    table = [
        "# Amazon Athena benchmark",
        "",
        "Independent reconstruction. Every trial passed the answer and table-count checks. "
        "SNS accepted the messages. No delivery endpoint was configured.",
        "",
        "Medians of three trials, including observed cold starts. See the companion CSV for start-specific results.",
        "",
        "| Input | Encoding | Rows | S3 event to SNS (s) | Rows/s | Athena (ms) | Scanned (MiB) |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for size in ["original", "10k", "100k", "1m"]:
        for fmt in ["plain", "gzip"]:
            group = [r for r in rows if r["workload"] == size and r["variant"] == fmt]

            def median(field, group=group):
                return statistics.median(x[field] for x in group)

            table.append(
                f"| {size} | {fmt} | {group[0]['input_rows']:,} | {median('event_to_publish_ms') / 1000:.3f} | "
                f"{median('rows_per_s'):,.0f} | {median('query_ms'):,.0f} | {median('scanned_bytes') / 2**20:.2f} |"
            )
    table.extend(
        [
            "",
            "Athena times include the eight count checks. S3 event latency excludes prior workbook extraction. "
            "Each warm Lambda peak can reflect the lifetime high-water mark of the execution environment. "
            "This sample is too small to estimate tail latency reliably. No Redshift timings were collected.",
        ]
    )
    (out / "athena-results.md").write_text("\n".join(table) + "\n", encoding="utf8")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("--out", type=Path, default=Path("results"))
    args = p.parse_args()
    if args.source.is_dir():
        data = [json.loads((args.source / (run + ".json")).read_text()) for run in matrix()]
    else:
        data = json.loads(args.source.read_text())
    export(data, args.out)
