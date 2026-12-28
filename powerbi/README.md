# Power BI dashboard

A five-page dashboard stored as code: a TMDL semantic model and a PBIR report. It works in the Power BI service, so Power BI Desktop is not needed. The model reads its CSVs from this repository over HTTPS, so online refresh needs no gateway while the repository is public.

| Page | Shows |
|---|---|
| Case file | Source row counts, crime reports by month, type and city |
| Investigation | How each clue narrows the suspects to one killer and one organiser (spoilers) |
| People | Age, income, cars and activity, with slicers |
| Pipeline benchmark | Speed, data scanned and throughput, plain against gzip |
| Notes | Sources, definitions and limits |

## Publish it online

You need a work or school account with a Power BI Pro licence or trial. Microsoft does not accept personal addresses such as Gmail.

1. At [app.powerbi.com](https://app.powerbi.com), create a workspace, for example `SQL Murder Mystery`.
2. Run:

   ```bash
   pip install -r powerbi/requirements.txt
   python powerbi/publish.py --workspace "SQL Murder Mystery"
   ```

   A browser window opens for you to sign in.
3. In the workspace, open the semantic model's **Settings > Data source credentials**. Choose **Anonymous** for `raw.githubusercontent.com` and privacy level **Public**. If the connection test fails, tick **Skip test connection**.
4. Select **Refresh now**, then open the report.

## Change it

```bash
python powerbi/prepare_data.py    # rebuild the CSVs (run pipeline/prepare.py first)
python powerbi/build_pbip.py      # rebuild the model and report
python powerbi/validate_pbip.py   # check schemas and field references
```

For a fork, run `build_pbip.py --repo you/your-fork` so the model reads your copy of the data.

## Model

`dim_date` and `dim_person` filter the event and gym check-in tables. `dim_date` also filters crime reports. `clue_steps`, `source_tables` and `fact_benchmark` stand alone. There are 18 measures.
