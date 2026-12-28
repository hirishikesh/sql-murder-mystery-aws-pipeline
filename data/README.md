# Dashboard data

`powerbi/` holds the CSVs the dashboard reads. `powerbi/prepare_data.py` in the repo root generates them.

They are adapted from [SQL Murder Mystery](https://github.com/NUKnightLab/sql-mysteries) by Joon Park and Cathy He, Northwestern University Knight Lab, and are shared under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). All people and events are fictional.

Changes made: tables joined into a star schema, dates reformatted, blank event names replaced with `[missing]`, and interview text, crime descriptions, addresses, number plates and ID numbers left out. `fact_benchmark.csv` is not from the source. It holds the benchmark results from this repository.
