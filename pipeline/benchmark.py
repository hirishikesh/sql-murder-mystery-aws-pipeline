"""Explicit opt-in runner. No Redshift provisioning or plan changes."""

import argparse
import csv
import json
import re
import secrets
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3

from model import EXPECTED, LIMIT, SIZES
from stack import REGION, ROOT, bundle_hashes, template


def matrix():
    for label in SIZES:
        for repeat in (1, 2, 3):
            for method in ("plain", "gzip") if repeat % 2 else ("gzip", "plain"):
                yield f"{label}_{method}_{repeat}"


def plan(session):
    state = session.client("freetier", region_name="us-east-1").get_account_plan_state()
    credits = state["accountPlanRemainingCredits"]
    now = datetime.now(timezone.utc)
    if (
        state["accountPlanType"] != "FREE"
        or state["accountPlanStatus"] != "ACTIVE"
        or state["accountPlanExpirationDate"] < now + timedelta(days=2)
        or credits["unit"] != "USD"
        or credits["amount"] < 5
    ):
        raise PermissionError("Active Free Plan with sufficient time and credit required")
    return dict(captured_utc=now.isoformat(), plan="FREE", remaining_usd=credits["amount"])


def log_report(message):
    result = {}
    for label, key in [
        ("Duration", "duration_ms"),
        ("Billed Duration", "billed_ms"),
        ("Max Memory Used", "peak_mb"),
        ("Init Duration", "init_ms"),
    ]:
        m = re.search(r"(?:^|\s)" + label + r":\s*([\d.]+)", message)
        if m:
            result[key] = float(m.group(1))
    if not {"duration_ms", "billed_ms", "peak_mb"} <= result.keys():
        raise ValueError("Incomplete CloudWatch REPORT")
    return result


def reports(logs, name, m):
    for stage in ("transform", "analysis"):
        fn = "analyze" if stage == "analysis" else stage
        meta = m[stage]
        request = meta["request_id"]
        for _attempt in range(16):
            results = logs.filter_log_events(
                logGroupName=f"/aws/lambda/{name}-{fn}",
                filterPattern=f'"REPORT RequestId: {request}"',
            )
            if results["events"]:
                meta.update(log_report(results["events"][0]["message"]))
                meta["gb_seconds"] = float(meta["memory_mb"]) * meta["billed_ms"] / 1024000
                break
            time.sleep(3)
        else:
            raise TimeoutError("Missing CloudWatch Lambda REPORT")


def trial(session, name, run, folder, reference):
    s3 = session.client("s3")
    data = (folder / (run.split("_")[0] + ".zip")).read_bytes()
    start = time.perf_counter()
    s3.put_object(Bucket=name + "-raw", Key="input/" + run + ".zip", Body=data, IfNoneMatch="*")
    upload_ms = (time.perf_counter() - start) * 1000
    while time.perf_counter() - start < 390:
        try:
            obj = s3.get_object(Bucket=name + "-processed", Key="metrics/" + run + ".json")
            m = json.loads(obj["Body"].read())
            break
        except s3.exceptions.NoSuchKey:
            time.sleep(1)
    else:
        raise TimeoutError("Pipeline failed or timed out: " + run)
    m["client_observed_ms"] = (time.perf_counter() - start) * 1000
    m["upload_ms"] = upload_ms
    if (
        m["backend"] != "athena"
        or m["run"] != run
        or m["answer"] != EXPECTED
        or m["verified_rows"] != reference["table_rows"]
        or m["hashes"] != reference["hashes"]
        or not m["sns_message_id"]
        or m["scanned_bytes"] > LIMIT
    ):
        raise RuntimeError("Verification failed: " + run)
    event = datetime.fromisoformat(m["transform"]["event_at"].replace("Z", "+00:00"))
    m["event_to_publish_ms"] = (m["analysis"]["published_at"] - event.timestamp()) * 1000
    m["rows_per_s"] = m["input_rows"] * 1000 / m["event_to_publish_ms"]
    reports(session.client("logs"), name, m)
    return m


def summary(rows, path):
    with path.open("w", newline="") as file:
        out = csv.writer(file)
        out.writerow(
            [
                "engine",
                "workload",
                "variant",
                "transform_cold",
                "analysis_cold",
                "metric",
                "n",
                "median",
                "p95_nearest_rank",
                "population_sd",
            ]
        )
        groups = {}
        for m in rows:
            size, v, _ = m["run"].split("_")
            key = (m["backend"], size, v, m["transform"]["cold"], m["analysis"]["cold"])
            groups.setdefault(key, []).append(m)
        for key, group in groups.items():
            for metric in [
                "event_to_publish_ms",
                "client_observed_ms",
                "rows_per_s",
                "scanned_bytes",
                "query_ms",
                "engine_ms",
                "transform_write_ms",
                "output_bytes",
            ]:
                values = sorted(x[metric] for x in group)
                n = len(values)
                out.writerow(
                    [
                        *key,
                        metric,
                        n,
                        statistics.median(values),
                        values[(95 * n + 99) // 100 - 1],
                        statistics.pstdev(values),
                    ]
                )


def save(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf8")


def cleanup(session, receipt):
    ident = receipt["id"]
    tag = receipt["tag"]
    name = "mystery-" + tag
    if not re.fullmatch(r"[0-9a-f]{16}", tag) or not re.fullmatch(
        r"arn:aws:cloudformation:eu-north-1:\d{12}:stack/" + name + r"/[a-f0-9-]+", ident
    ):
        raise ValueError("Invalid stack receipt")
    cf = session.client("cloudformation")
    st = cf.describe_stacks(StackName=ident)["Stacks"][0]
    if st["StackStatus"] == "DELETE_COMPLETE":
        return
    if st["StackId"] != ident or {"Key": "MysteryRun", "Value": tag} not in st["Tags"]:
        raise PermissionError("Stack ownership mismatch")
    if st["StackStatus"].endswith("_IN_PROGRESS"):
        raise RuntimeError("Wait for the stack operation before cleanup")
    s3 = session.client("s3")
    owned = cf.list_stack_resources(StackName=ident)["StackResourceSummaries"]
    for r in owned:
        if r["ResourceType"] != "AWS::S3::Bucket" or r["ResourceStatus"] not in (
            "CREATE_COMPLETE",
            "DELETE_FAILED",
        ):
            continue
        b = r["PhysicalResourceId"]
        if b not in [name + "-raw", name + "-processed"]:
            raise PermissionError("Bucket mismatch")
        pages = s3.get_paginator("list_objects_v2").paginate(
            Bucket=b, ExpectedBucketOwner=ident.split(":")[4]
        )
        for page in pages:
            objects = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objects:
                res = s3.delete_objects(
                    Bucket=b, Delete={"Objects": objects}, ExpectedBucketOwner=ident.split(":")[4]
                )
                if res.get("Errors"):
                    raise RuntimeError("Bucket cleanup failed")
    cf.delete_stack(StackName=ident)
    cf.get_waiter("stack_delete_complete").wait(
        StackName=ident, WaiterConfig={"Delay": 8, "MaxAttempts": 100}
    )
    final = cf.describe_stacks(StackName=ident)["Stacks"][0]
    if final["StackStatus"] != "DELETE_COMPLETE":
        raise RuntimeError("Teardown unverified")
    print("CloudFormation DELETE_COMPLETE")


def run(session, folder):
    checks = json.loads((ROOT / "local-validation.json").read_text())
    before = plan(session)
    tag = secrets.token_hex(8)
    name = "mystery-" + tag
    path = folder / name
    path.mkdir()
    save(path / "before.json", before)
    cf = session.client("cloudformation")
    body = json.dumps(template(tag, bundle_hashes(folder)))
    cf.validate_template(TemplateBody=body)
    stack = cf.create_stack(
        StackName=name,
        TemplateBody=body,
        Capabilities=["CAPABILITY_IAM"],
        Tags=[{"Key": "MysteryRun", "Value": tag}],
        OnFailure="ROLLBACK",
    )
    receipt = {"id": stack["StackId"], "tag": tag}
    save(path / "receipt.json", receipt)
    print("Private run directory:", path, flush=True)
    results = []
    try:
        cf.get_waiter("stack_create_complete").wait(
            StackName=receipt["id"], WaiterConfig={"Delay": 7, "MaxAttempts": 100}
        )
        config = session.client("athena").get_work_group(WorkGroup=name)["WorkGroup"][
            "Configuration"
        ]
        if (
            config["BytesScannedCutoffPerQuery"] != LIMIT
            or not config["EnforceWorkGroupConfiguration"]
        ):
            raise RuntimeError("Scan limit not enforced")
        for run_id in matrix():
            checkpoint = plan(session)
            if before["remaining_usd"] - checkpoint["remaining_usd"] >= 1:
                raise RuntimeError("Observed credit decrease reached $1. Billing can lag.")
            reference = next(
                x for x in checks if run_id == x["workload"] + "_" + x["variant"] + "_" + run_id[-1]
            )
            m = trial(session, name, run_id, folder, reference)
            m["account_snapshot_before"] = checkpoint
            save(path / (run_id + ".json"), m)
            results.append(m)
            summary(results, path / "athena-summary.csv")
            print(run_id, m["event_to_publish_ms"], m["scanned_bytes"], flush=True)
    finally:
        cleanup(session, receipt)
        save(path / "teardown.json", {"status": "DELETE_COMPLETE", "time": time.time()})
        save(path / "after.json", plan(session))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("operation", choices=["preflight", "run", "cleanup", "reconcile"])
    p.add_argument("--profile", required=True)
    p.add_argument("--directory", type=Path, default=Path("private"))
    p.add_argument("--approved-free-plan-only", action="store_true")
    args = p.parse_args()
    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    if args.operation == "preflight":
        print(plan(session))
    elif args.operation == "reconcile":
        start = json.loads((args.directory / "before.json").read_text())
        end = plan(session)
        save(
            args.directory / "reconciliation.json",
            dict(
                before=start,
                after=end,
                observed_account_decrease_usd=start["remaining_usd"] - end["remaining_usd"],
                project_attribution="unconfirmed, balance may include unrelated usage or new credits",
            ),
        )
    elif not args.approved_free_plan_only:
        p.error("Deployment or cleanup requires approval")
    elif args.operation == "cleanup":
        cleanup(session, json.loads((args.directory / "receipt.json").read_text()))
    else:
        run(session, args.directory)
