# Pipeline details

How the pipeline works, how to deploy it and how the measurements are defined. The results are in the [main README](../README.md) and in `results/`. Run every command below from this folder.

## Architecture

```mermaid
flowchart LR
  DB[SQLite] --> WB[Excel workbook] --> CSV[Eight CSVs per ZIP]
  CSV --> Raw[Private S3 raw]
  Raw -->|input ZIP| ETL[Transform Lambda]
  ETL --> Data[Private S3 processed]
  Data -->|ready manifest| Q[Analysis Lambda]
  Q --> Glue[Glue metadata]
  Q --> Athena[Athena engine 3]
  Athena --> Data
  Q -. deferred COPY .-> RS[Redshift]
  Q -->|validated answers| SNS[SNS FIFO]
  ETL --> CW[CloudWatch logs]
  Q --> CW
  Driver[Console benchmark driver] --> Raw
  CW --> Driver
```

The workbook contains one worksheet per source data table. The empty puzzle checker table stays local. A single ZIP provides a consistent batch boundary and contains the eight CSV files. The two processing Lambdas use the standard library to avoid a pandas deployment layer. A third, temporary console-only Lambda schedules sequential trials and collects logs when no workstation CLI profile exists. The normal profile-based runner performs this work locally instead.

The transform verifies the input digest, exact table set, headers, numeric types and total row count. It canonicalizes line breaks and tabs before writing one headerless TSV per table. It writes the ready manifest last. The analysis function registers eight isolated external tables using Glue APIs, executes the same clue-based SQL with eight count checks, verifies one exact answer pair and publishes to an unsubscribed FIFO topic. This measures SNS acceptance only. S3 conditional writes suppress duplicate events. Query client tokens and SNS deduplication IDs are deterministic within a stack. A partial failure stops the run. Locks deliberately prevent automatic replays after an ambiguous publish. Investigate the logs, then start a fresh isolated stack for a rerun.

### Source and relationships

Joon Park and Cathy He created the [SQL Murder Mystery](https://github.com/NUKnightLab/sql-mysteries) at Northwestern University Knight Lab. The project identifies [MIT](https://github.com/NUKnightLab/sql-mysteries/blob/master/LICENSE) for its original code and [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) for original text and other content. Preserve attribution, label transformations and apply share-alike terms when distributing adapted content. The downloaded database, workbook and CSV bundles are excluded from this repository. The dashboard CSVs in `../data` are adapted from them.

| Table | Original rows | Key or relationship |
|---|---:|---|
| person | 10,011 | id PK, license_id to drivers_license, ssn to income |
| drivers_license | 10,007 | id PK |
| income | 7,514 | ssn PK |
| interview | 4,991 | person_id to person |
| facebook_event_checkin | 20,011 | person_id to person |
| get_fit_now_member | 184 | id PK, person_id to person |
| get_fit_now_check_in | 2,703 | membership_id to member |
| crime_scene_report | 1,228 | no declared primary key |

The exact source SHA-256 is pinned in `prepare.py`. The original contains 2,497 unmatched income references and five unmatched licence references. Preserve them in the baseline. Blank or whitespace-only text appears in 289 descriptions, 280 event names and 1,253 interview transcripts. Transformation replaces those blanks with `[missing]`. The generated inputs keep the witnesses, suspects and relevant events, then add controlled groups of related rows to reach an exact total across the tables. Generated relationships and parent keys are validated. Repeated synthetic values compress unusually well, so extrapolation to production data would be misleading.

The January 15, 2018 SQL City report identifies two witnesses. The interviews point to a gold gym membership beginning 48Z, plate fragment H42W and a January 9 visit. The suspect describes a red-haired woman driving a Tesla Model S who attended the December 2017 SQL Symphony Concert three times. The original database checker verified Jeremy Bowers as killer and Miranda Priestly as organizer. The SQL uses the clues. The expected names are used only for validation.

## Local reproduction

Use Python 3.12 in an isolated environment. The first preparation downloads the pinned SQLite file unless it is already present.

```powershell
python -m pip install -r requirements.txt
python prepare.py
python validate.py private
python -m unittest -v
```

For the same source file, workbook and worksheet data are compared cell by cell. The final generated analytical SQL runs against the local normalized tables in both formats. The validation compares uncompressed SHA-256 values across encodings. Tests use in-memory mocks with no AWS network access.

## Free Plan experiment

The matrix is four sizes × two encodings × three runs. The 10k plain smoke trial is included once. Plain TSV is the baseline. Gzip level 1 measures the CPU and scan trade-off with identical logical content. Athena result reuse is disabled. The query includes row-count checks, so its latency measures the combined investigation and validation workload. The 256 MiB per-query cutoff applies to a new enforced workgroup. A cutoff may be exceeded before cancellation. It does not impose a dollar ceiling.

The estimate made before the run was under USD 1 of credits and USD 0 out of pocket while the Free Plan is active. At the illustrative [Athena rate](https://aws.amazon.com/athena/pricing/) of USD 5/TB, 24 queries scanning 256 MiB each correspond to about USD 0.032 before rounding. The [Lambda pricing example](https://aws.amazon.com/lambda/pricing/) gives USD 0.0000166667/GB-second. Even 24 pairs at the full timeout plus two controller runs at their full timeout would be around USD 0.11 at that rate before allocations. Allow headroom for S3 requests and storage, CloudWatch, SNS and region differences. The experiment creates up to 192 table definitions in one database with no Glue ETL jobs or crawlers. See [Glue pricing](https://aws.amazon.com/glue/pricing/) and the [AWS Free Plan terms](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html). Estimates do not establish actual credit usage. The estimate made after the run, from measured usage, is in `results/estimated-costs.csv`.

### Console deployment

1. Require an active Free Plan, adequate remaining balance, explicit cost approval, and authorization for the temporary IAM roles. Stop on any upgrade prompt. Record balances in the AWS Billing console before and after the trial and again after billing updates.
2. Run `python console.py private` locally. The generated JSON has a random suffix and pinned hashes for these exact ZIP files. In CloudFormation in eu-north-1, upload this template, use the file stem as the stack name and keep rollback enabled. Review resources and permissions before submission. Track the console staging object and any dedicated staging bucket for cleanup.
3. After CREATE_COMPLETE, upload the four ZIP files to the root of the new raw bucket, keeping their filenames. Upload `smoke.go` separately. Verify `audit/smoke.json` in the processed bucket before uploading `matrix.go` to the raw bucket. The controller rejects a missing smoke result, checks the scan cap and permits each marker once. It writes `audit/progress.json` as runs complete and `audit/failure.json` on handled errors. Never upload additional markers to bypass a failure.
4. Download `audit/athena.json` to a private directory and run `python report.py private/athena.json`. The report verifies every trial against local validation and exports two CSVs and an overview. Do not publish the private JSON or account identifiers.
5. After saving evidence and verifying no active work remains, empty only the two new buckets, delete this stack and verify DELETE_COMPLETE. Remove the uploaded template and delete a newly created staging bucket only if verified exclusive to this project. Check for remaining functions, groups, topics, Glue database, roles, workgroup and buckets. Lifecycle expiration is a fallback for data objects only.

### Profile-based alternative

The local runner reads an existing AWS profile. Run `python benchmark.py preflight --profile PROFILE` to check the account plan. It stops if the API is inaccessible, the plan is not active and FREE, the balance is under USD 5 or fewer than two days remain. After separate approval, `python benchmark.py run --profile PROFILE --approved-free-plan-only` runs the matrix using an isolated stack. The CLI runner automatically attempts cleanup in a finally block. Keep the printed private run directory. For interrupted runs use `python benchmark.py cleanup --profile PROFILE --directory RUN_DIRECTORY --approved-free-plan-only` only with its original tagged stack receipt. The console path has a separate manual cleanup procedure.

Use `python report.py RUN_DIRECTORY` for completed profile runs. Use `python benchmark.py reconcile --profile PROFILE --directory RUN_DIRECTORY` after billing settles. An account balance change can include unrelated usage or credits. A rounded zero change does not prove zero service consumption.

### Measurement definitions

- Event-to-publish time starts at the S3 event timestamp and ends after SNS accepts the verified answer. Throughput is all input rows divided by this interval. Client-observed time includes the trial PUT and polling. Human interaction and workbook preparation fall outside both metrics.
- The raw record includes input and output bytes, table rows, transform/write time, Glue registration time, Athena planning, queue, execution and total times, scanned bytes and cold-start flags. Lambda REPORT logs provide billed duration, peak memory and initialization where available. Billed GB-seconds equal allocated MiB × billed milliseconds / 1,024,000. Warm peak memory may reflect the high-water mark of the execution environment.
- Group by size, encoding and the two observed cold flags. Report median, population standard deviation and nearest-rank p95 with sample counts. With three or fewer samples, p95 is just the maximum. Treat this as a pilot.

### Deferred backend

Both adapter classes in `backends.py` accept a session, bucket, database and workgroup and implement `execute(run, manifest)`. Athena queries S3 directly. Redshift requires separate approval, a preexisting Serverless workgroup and a default COPY role with read access to the project data. The Redshift adapter batches temporary-table DDL, bulk COPY and the same query through the Data API. Only the Athena adapter is packaged into the Free Plan stack. Do not treat Athena times as Redshift ingestion or query performance.
