# SQL Murder Mystery: serverless AWS pipeline and Power BI dashboard

A serverless pipeline that loads an eight-table crime database into AWS, solves the case in SQL, checks the answer and reports it in Power BI.

I first built this pipeline in a guided capstone in 2023. The original code and data were lost, so I rebuilt it in December 2026 and benchmarked it on AWS.

```mermaid
flowchart LR
  DB[SQLite] --> XL[Excel workbook] --> CSV[8 CSVs per ZIP]
  CSV --> Raw[S3 raw]
  Raw --> T[Transform Lambda]
  T --> Done[S3 processed]
  Done --> A[Analysis Lambda]
  A --> Glue[Glue Data Catalog]
  A --> Athena[Athena]
  A -. optional .-> RS[Redshift]
  A --> SNS[SNS]
  CSV --> PBI[Power BI dashboard]
```

## Results

Measured in Stockholm (eu-north-1) on 28 December 2026: 24 runs, covering 4 data sizes, plain and gzip, 3 repeats each. Every run passed the answer, row-count and hash checks. Values are medians.

| Rows | Encoding | Upload to result (s) | Rows/s | Athena (s) | Scanned (MB) |
|---|---|---:|---:|---:|---:|
| 10,000 | plain | 6.91 | 1,447 | 1.66 | 0.95 |
| 10,000 | gzip | 6.12 | 1,634 | 1.59 | 0.11 |
| 56,649 (original) | plain | 6.57 | 8,628 | 1.73 | 6.35 |
| 56,649 (original) | gzip | 6.40 | 8,854 | 1.78 | 2.87 |
| 100,000 | plain | 7.12 | 14,055 | 1.94 | 9.53 |
| 100,000 | gzip | 6.39 | 15,652 | 1.66 | 1.08 |
| 1,000,000 | plain | 14.23 | 70,255 | 1.92 | 95.33 |
| 1,000,000 | gzip | 14.20 | 70,445 | 2.06 | 10.79 |

- **Gzip cut the data Athena scanned by 54.9%** on the original dataset, and by 88.7% at one million rows.
- **It did not make the pipeline faster.** At one million rows the transform Lambda takes about 8 of the 14 seconds, so scanning less barely matters.
- **Cost:** about $0.013 at list price for the whole benchmark. This is an estimate, not a bill.

### Limits

- The larger datasets are synthetic and repetitive, so they compress better than real data. The original dataset is the fairer guide.
- Three runs per group is a pilot. Small timing differences are not meaningful.
- The Redshift backend is written and tested against mocks only. It has not been run, so there are no Redshift timings here.
- The transform runs in Lambda. It does not use Spark.

## What is in the repo

| Folder | Contents |
|---|---|
| [`pipeline/`](pipeline/README.md) | Data preparation, Lambda handlers, Athena and Redshift backends, CloudFormation template, benchmark, tests |
| `pipeline/results/` | Results for each run, compression comparison, cost estimate |
| [`powerbi/`](powerbi/README.md) | Power BI project as code, with scripts to build, validate and publish it |
| [`data/`](data/README.md) | CSVs behind the dashboard |

## Run it locally

Python 3.12. No AWS account needed.

```bash
pip install -r pipeline/requirements.txt
cd pipeline
python prepare.py            # downloads the pinned database and builds the inputs
python validate.py private   # runs the same SQL locally and checks the answer
python -m unittest
```

Deploying to AWS creates billable resources. See [`pipeline/README.md`](pipeline/README.md) first.

## Licence

Code is [MIT](LICENSE). The data comes from [SQL Murder Mystery](https://github.com/NUKnightLab/sql-mysteries) by Joon Park and Cathy He (Northwestern University Knight Lab) and stays under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
