# Amazon Athena benchmark

Independent reconstruction. Every trial passed the answer and table-count checks. SNS accepted the messages. No delivery endpoint was configured.

Medians of three trials, including observed cold starts. See the companion CSV for start-specific results.

| Input | Encoding | Rows | S3 event to SNS (s) | Rows/s | Athena (ms) | Scanned (MiB) |
|---|---|---:|---:|---:|---:|---:|
| original | plain | 56,649 | 6.566 | 8,628 | 1,733 | 6.05 |
| original | gzip | 56,649 | 6.398 | 8,854 | 1,775 | 2.73 |
| 10k | plain | 10,000 | 6.909 | 1,447 | 1,658 | 0.91 |
| 10k | gzip | 10,000 | 6.122 | 1,634 | 1,589 | 0.11 |
| 100k | plain | 100,000 | 7.115 | 14,055 | 1,938 | 9.09 |
| 100k | gzip | 100,000 | 6.389 | 15,652 | 1,662 | 1.03 |
| 1m | plain | 1,000,000 | 14.234 | 70,255 | 1,916 | 90.92 |
| 1m | gzip | 1,000,000 | 14.195 | 70,445 | 2,058 | 10.29 |

Athena times include the eight count checks. S3 event latency excludes prior workbook extraction. Each warm Lambda peak can reflect the lifetime high-water mark of the execution environment. This sample is too small to estimate tail latency reliably. No Redshift timings were collected.
