"""S3 event handlers. Publish only after validating all eight physical tables."""

import json
import os
import time
from urllib.parse import unquote_plus

import boto3
from botocore.config import Config

from backends import Athena
from model import LIMIT, SIZES, check_run, digest, transform

COLD = True


def event_key(record, bucket, prefix, suffix):
    obj = record["s3"]
    key = unquote_plus(obj["object"]["key"])
    if obj["bucket"]["name"] != bucket or not key.startswith(prefix) or not key.endswith(suffix):
        raise ValueError("Unexpected event")
    run = key[len(prefix) : -len(suffix)]
    check_run(run)
    if obj["object"]["size"] > LIMIT:
        raise ValueError("Object too large")
    return key, run


def claim(s3, bucket, key, body=b"1"):
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*")
        return True
    except s3.exceptions.ClientError as e:
        if e.response["ResponseMetadata"]["HTTPStatusCode"] == 412:
            return False
        raise


def read(s3, bucket, key):
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def handler(event, context):
    global COLD
    cold, COLD = COLD, False
    env = os.environ
    s3 = boto3.client("s3")
    dest = env["PROCESSED"]
    for rec in event["Records"]:
        start = time.time()
        stage = env["STAGE"]
        meta = dict(
            cold=cold,
            request_id=context.aws_request_id,
            memory_mb=context.memory_limit_in_mb,
            started=start,
            event_at=rec["eventTime"],
        )
        if stage == "transform":
            key, run = event_key(rec, env["RAW"], "input/", ".zip")
            path = f"ready/{run}.json"
            if not claim(s3, dest, "locks/transform/" + run):
                continue
            payload = read(s3, env["RAW"], key)
            label = check_run(run)[0]
            if digest(payload) != json.loads(env["BUNDLES"])[label]:
                raise ValueError("Unapproved input digest")

            def sink(table, data, ext, run=run):
                if not claim(s3, dest, f"data/{run}/{table}/rows" + ext, data):
                    raise RuntimeError("Nonempty destination")

            manifest = transform(payload, run, sink)
            meta["elapsed_ms"] = (time.time() - start) * 1000
            manifest.update(transform=meta, run=run)
            claim(s3, dest, path, json.dumps(manifest).encode())
        elif stage == "analyze":
            key, run = event_key(rec, dest, "ready/", ".json")
            if not claim(s3, dest, "locks/analyze/" + run):
                continue
            manifest = json.loads(read(s3, dest, key))
            if manifest["run"] != run or manifest["input_rows"] != SIZES[check_run(run)[0]]:
                raise ValueError("Wrong manifest")
            engine = Athena(boto3.Session(), dest, env["DB"], env["WG"])
            result = engine.execute(run, manifest)
            # One publish attempt per run. Ambiguous failures require inspection.
            sns = boto3.client("sns", config=Config(retries={"total_max_attempts": 1}))
            notice = sns.publish(
                TopicArn=env["TOPIC"],
                Message=json.dumps({"run": run, "backend": "athena", "answer": result["answer"]}),
                MessageGroupId="benchmark",
                MessageDeduplicationId=run,
            )
            meta.update(elapsed_ms=(time.time() - start) * 1000, published_at=time.time())
            result.update(manifest, analysis=meta, sns_message_id=notice["MessageId"])
            claim(s3, dest, "metrics/" + run + ".json", json.dumps(result).encode())
        else:
            raise ValueError(stage)
        print(json.dumps(dict(run=run, stage=stage, **meta)))
