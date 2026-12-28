"""Generate a disposable, isolated Athena stack. No cloud calls at import time."""

import ast
import json
import re
from pathlib import Path

from model import LIMIT, SIZES, digest

ROOT = Path(__file__).resolve().parent
REGION = "eu-north-1"


def bundle_hashes(directory):
    return {k: digest((directory / (k + ".zip")).read_bytes()) for k in SIZES}


def code():
    model = (ROOT / "model.py").read_text()
    backend = (ROOT / "backends.py").read_text().split("class Redshift:")[0]
    body = model + "\n" + backend + "\n" + (ROOT / "handlers.py").read_text()
    module = ast.parse(body)
    module.body = [
        node
        for node in module.body
        if not (isinstance(node, ast.ImportFrom) and node.module in ("model", "backends"))
    ]
    for node in module.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "SQL":
            node.value = ast.Constant(value=(ROOT / "investigate.sql").read_text().strip())
    return ast.unparse(module)


def template(tag, hashes):
    if not re.fullmatch("[a-f0-9]{16}", tag):
        raise ValueError("Expected generated suffix")
    name = "mystery-" + tag
    raw, done = name + "-raw", name + "-processed"
    db = "mystery_" + tag
    r = {}

    def add(key, kind, **properties):
        r[key] = {"Type": "AWS::" + kind, "Properties": properties}

    def arn(key):
        return {"Fn::GetAtt": [key, "Arn"]}

    def allow(actions, resources):
        return dict(Effect="Allow", Action=actions.split(), Resource=resources)

    def bucket(key, b, fn, prefix, suffix):
        add(
            key,
            "S3::Bucket",
            BucketName=b,
            OwnershipControls={"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
            PublicAccessBlockConfiguration=dict(
                BlockPublicAcls=True,
                BlockPublicPolicy=True,
                IgnorePublicAcls=True,
                RestrictPublicBuckets=True,
            ),
            BucketEncryption={
                "ServerSideEncryptionConfiguration": [
                    {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                ]
            },
            LifecycleConfiguration={"Rules": [dict(Status="Enabled", ExpirationInDays=2)]},
            NotificationConfiguration={
                "LambdaConfigurations": [
                    {
                        "Event": "s3:ObjectCreated:Put",
                        "Function": arn(fn),
                        "Filter": {
                            "S3Key": {
                                "Rules": [
                                    dict(Name="prefix", Value=prefix),
                                    dict(Name="suffix", Value=suffix),
                                ]
                            }
                        },
                    }
                ]
            },
        )
        r[key]["DependsOn"] = fn + "Permission"

    add("Topic", "SNS::Topic", TopicName=name + ".fifo", FifoTopic=True)
    add(
        "Database",
        "Glue::Database",
        CatalogId={"Ref": "AWS::AccountId"},
        DatabaseInput={"Name": db},
    )
    add(
        "Workgroup",
        "Athena::WorkGroup",
        Name=name,
        State="ENABLED",
        RecursiveDeleteOption=True,
        WorkGroupConfiguration=dict(
            BytesScannedCutoffPerQuery=LIMIT,
            EnforceWorkGroupConfiguration=True,
            PublishCloudWatchMetricsEnabled=True,
            EngineVersion={"SelectedEngineVersion": "Athena engine version 3"},
            ResultConfiguration={
                "OutputLocation": "s3://" + done + "/results/",
                "EncryptionConfiguration": {"EncryptionOption": "SSE_S3"},
            },
        ),
    )
    s = "arn:aws:s3:::"
    acct = "$" + "{AWS::AccountId}"
    glue = "arn:aws:glue:" + REGION + ":" + acct + ":"
    for fn, source in [("Transform", raw), ("Analyze", done)]:
        physical = name + "-" + fn.lower()
        add(fn + "Log", "Logs::LogGroup", LogGroupName="/aws/lambda/" + physical, RetentionInDays=1)
        policies = [allow("logs:CreateLogStream logs:PutLogEvents", arn(fn + "Log"))]
        env = dict(PROCESSED=done, STAGE=fn.lower())
        if fn == "Transform":
            env.update(RAW=raw, BUNDLES=json.dumps(hashes))
            policies += [
                allow("s3:GetObject", s + raw + "/input/*"),
                allow(
                    "s3:PutObject",
                    [s + done + "/" + p + "/*" for p in ["data", "ready", "locks/transform"]],
                ),
            ]
        else:
            env.update(DB=db, WG=name, TOPIC={"Ref": "Topic"})
            policies += [
                allow("s3:ListBucket s3:GetBucketLocation s3:ListBucketMultipartUploads", s + done),
                allow(
                    "s3:GetObject",
                    [s + done + "/" + p + "/*" for p in ["ready", "data", "results"]],
                ),
                allow(
                    "s3:PutObject",
                    [s + done + "/" + p + "/*" for p in ["results", "metrics", "locks/analyze"]],
                ),
                allow(
                    "s3:AbortMultipartUpload s3:ListMultipartUploadParts", s + done + "/results/*"
                ),
                allow(
                    "glue:GetDatabase glue:GetTable glue:CreateTable glue:GetPartitions glue:BatchGetPartition",
                    [
                        {"Fn::Sub": glue + p}
                        for p in ["catalog", "database/" + db, "table/" + db + "/*"]
                    ],
                ),
                allow(
                    "athena:StartQueryExecution athena:GetQueryExecution athena:GetQueryResults athena:StopQueryExecution athena:GetWorkGroup",
                    {"Fn::Sub": "arn:aws:athena:" + REGION + ":" + acct + ":workgroup/" + name},
                ),
                allow("sns:Publish", {"Ref": "Topic"}),
            ]
        add(
            fn + "Role",
            "IAM::Role",
            AssumeRolePolicyDocument={
                "Version": "2012-10-17",
                "Statement": [
                    dict(
                        Effect="Allow",
                        Principal={"Service": "lambda.amazonaws.com"},
                        Action="sts:AssumeRole",
                    )
                ],
            },
            Policies=[
                dict(
                    PolicyName="RunOnly",
                    PolicyDocument={"Version": "2012-10-17", "Statement": policies},
                )
            ],
        )
        add(
            fn,
            "Lambda::Function",
            FunctionName=physical,
            Runtime="python3.12",
            Handler="index.handler",
            Role=arn(fn + "Role"),
            Code={"ZipFile": code()},
            MemorySize=1024 if fn == "Transform" else 512,
            Timeout=180 if fn == "Transform" else 150,
            Environment={"Variables": env},
        )
        add(
            fn + "Async",
            "Lambda::EventInvokeConfig",
            FunctionName={"Ref": fn},
            Qualifier="$LATEST",
            MaximumRetryAttempts=0,
            MaximumEventAgeInSeconds=300,
        )
        add(
            fn + "Permission",
            "Lambda::Permission",
            Action="lambda:InvokeFunction",
            FunctionName={"Ref": fn},
            Principal="s3.amazonaws.com",
            SourceAccount={"Ref": "AWS::AccountId"},
            SourceArn=s + source,
        )
    bucket("Raw", raw, "Transform", "input/", ".zip")
    bucket("Processed", done, "Analyze", "ready/", ".json")
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "Temporary independent Athena reconstruction",
        "Resources": r,
    }
