"""Generate the Power BI project (TMDL semantic model + PBIR report) for the dashboard.

The model reads its CSVs over HTTPS from this GitHub repository, so it refreshes in the
Power BI service without Power BI Desktop or a data gateway.

Usage:
    python powerbi/build_pbip.py
    python powerbi/build_pbip.py --repo someone/fork --branch main
"""
import argparse
import json
import shutil
import uuid
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NAME = "SQLMurderMystery"
SM_DIR = HERE / f"{NAME}.SemanticModel"
RPT_DIR = HERE / f"{NAME}.Report"
SCHEMA = "https://developer.microsoft.com/json-schemas/fabric"
VISUAL_SCHEMA = f"{SCHEMA}/item/report/definition/visualContainer/2.10.0/schema.json"
NS = uuid.UUID("b1d2a5f0-6f0e-4f53-9b0c-52f5b8f6a9d1")

BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"
INK, INK_2, PAGE_BG = "#0b0b0b", "#52514e", "#F4F4F1"


def tag(*parts: str) -> str:
    """Deterministic lineage tag so regenerating does not churn the files."""
    return str(uuid.uuid5(NS, "/".join(parts)))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def write_json(path: Path, obj) -> None:
    write(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


# ── Semantic model (TMDL) ─────────────────────────────────────────────────────

TABLES = ["dim_date", "dim_person", "fact_crimes", "fact_event_checkins", "fact_gym_checkins",
          "clue_steps", "source_tables", "fact_benchmark"]
HIDDEN = {"person_id", "crime_id", "step_order", "remaining", "row_count", "workload_order", "is_correct"}
SORT_BY = {("fact_benchmark", "workload"): "workload_order"}

MEASURES = {
    "source_tables": [("Source Rows", "SUM ( source_tables[row_count] )", "#,0", "Data")],
    "fact_crimes": [("Crimes", "COUNTROWS ( fact_crimes )", "#,0", "Case")],
    "fact_event_checkins": [("Event Check-ins", "COUNTROWS ( fact_event_checkins )", "#,0", "People")],
    "fact_gym_checkins": [("Gym Check-ins", "COUNTROWS ( fact_gym_checkins )", "#,0", "People")],
    "dim_person": [
        ("People", "COUNTROWS ( dim_person )", "#,0", "People"),
        ("Average Income", "AVERAGE ( dim_person[annual_income] )", "#,0", "People"),
        ("Income Coverage %", "DIVIDE ( COUNT ( dim_person[annual_income] ), [People] )", "0.0%", "People"),
        ("Culprits", 'CALCULATE ( [People], KEEPFILTERS ( dim_person[case_role] <> "Other" ) )', "0", "Case"),
    ],
    "clue_steps": [
        ("Killer Suspects", 'CALCULATE ( SUM ( clue_steps[remaining] ), clue_steps[case] = "Killer" )',
         "#,0", "Case"),
        ("Organiser Suspects", 'CALCULATE ( SUM ( clue_steps[remaining] ), clue_steps[case] = "Organiser" )',
         "#,0", "Case"),
    ],
    "fact_benchmark": [
        ("Benchmark Runs", "COUNTROWS ( fact_benchmark )", "0", "Benchmark"),
        ("Correct Runs %", "DIVIDE ( SUM ( fact_benchmark[is_correct] ), [Benchmark Runs] )", "0%", "Benchmark"),
        ("Median End-to-end (s)", "MEDIAN ( fact_benchmark[end_to_end_s] )", "0.0", "Benchmark"),
        ("Median Athena (s)", "MEDIAN ( fact_benchmark[athena_s] )", "0.00", "Benchmark"),
        ("Median Scanned (MB)", "MEDIAN ( fact_benchmark[scanned_mb] )", "0.00", "Benchmark"),
        ("Median Rows per Second", "MEDIAN ( fact_benchmark[rows_per_s] )", "#,0", "Benchmark"),
        ("Gzip Scan Reduction %",
         "VAR plain = CALCULATE ( [Median Scanned (MB)], fact_benchmark[encoding] = \"Plain\" )\n"
         "VAR gzip = CALCULATE ( [Median Scanned (MB)], fact_benchmark[encoding] = \"Gzip\" )\n"
         "RETURN DIVIDE ( plain - gzip, plain )", "0.0%", "Benchmark"),
        ("Original Data Scan Reduction %",
         "CALCULATE ( [Gzip Scan Reduction %], ALL ( fact_benchmark ),\n"
         "    fact_benchmark[workload] = \"Original (56.6K)\" )", "0.0%", "Benchmark"),
    ],
}

RELATIONSHIPS = [
    ("fact_crimes", "date", "dim_date", "date"),
    ("fact_event_checkins", "date", "dim_date", "date"),
    ("fact_gym_checkins", "date", "dim_date", "date"),
    ("fact_event_checkins", "person_id", "dim_person", "person_id"),
    ("fact_gym_checkins", "person_id", "dim_person", "person_id"),
]


def _column_types(csv: Path) -> dict[str, str]:
    sample = pd.read_csv(csv, low_memory=False).convert_dtypes()
    types = {}
    for col, dt in sample.dtypes.items():
        if col == "date":
            types[col] = "dateTime"
        elif pd.api.types.is_integer_dtype(dt):
            types[col] = "int64"
        elif pd.api.types.is_float_dtype(dt):
            types[col] = "double"
        else:
            types[col] = "string"
    return types


M_TYPES = {"dateTime": "type date", "int64": "Int64.Type", "double": "type number", "string": "type text"}
FORMATS = {"dateTime": "dd/mm/yyyy", "int64": "0", "double": "0.##"}


def _indent(text: str, tabs: int) -> str:
    return "\n".join("\t" * tabs + line for line in text.splitlines())


def write_platform(folder: Path, kind: str) -> None:
    """Item metadata that Fabric Git integration and fabric-cicd use to recognise the folder."""
    write_json(folder / ".platform", {
        "$schema": f"{SCHEMA}/gitIntegration/platformProperties/2.0.0/schema.json",
        "metadata": {"type": kind, "displayName": "SQL Murder Mystery"},
        "config": {"version": "2.0", "logicalId": tag("platform", kind)}})


def table_tmdl(name: str, types: dict[str, str]) -> str:
    out = [f"table {name}", f"\tlineageTag: {tag(name)}"]
    if name == "dim_date":
        out.append("\tdataCategory: Time")
    out.append("")

    for m_name, expr, fmt, folder in MEASURES.get(name, []):
        if "\n" in expr:
            out.append(f"\tmeasure '{m_name}' =")
            out.append(_indent(expr, 3))
        else:
            out.append(f"\tmeasure '{m_name}' = {expr}")
        out += [f"\t\tformatString: {fmt}", f"\t\tdisplayFolder: {folder}",
                f"\t\tlineageTag: {tag(name, 'measure', m_name)}", ""]

    for col, dtype in types.items():
        is_key = (name, col) in {("dim_date", "date"), ("dim_person", "person_id")}
        summarize = "none"
        out.append(f"\tcolumn {col}")
        out.append(f"\t\tdataType: {dtype}")
        if is_key:
            out.append("\t\tisKey")
        if dtype in FORMATS:
            out.append(f"\t\tformatString: {FORMATS[dtype]}")
        if col in HIDDEN:
            out.append("\t\tisHidden")
        out += [f"\t\tlineageTag: {tag(name, col)}", f"\t\tsummarizeBy: {summarize}", f"\t\tsourceColumn: {col}"]
        if (name, col) in SORT_BY:
            out.append(f"\t\tsortByColumn: {SORT_BY[(name, col)]}")
        out += ["", "\t\tannotation SummarizationSetBy = Automatic", ""]
        if dtype == "dateTime":
            out[-1:] = ["", "\t\tannotation UnderlyingDateTimeDataType = Date", ""]

    type_list = ", ".join(f'{{"{c}", {M_TYPES[t]}}}' for c, t in types.items())
    m = (
        "let\n"
        f'    Source = Csv.Document(Web.Contents("https://raw.githubusercontent.com", '
        f'[RelativePath = RepoPath & "{name}.csv"]), '
        "[Delimiter=\",\", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),\n"
        "    Headers = Table.PromoteHeaders(Source, [PromoteAllScalars=true]),\n"
        f'    Typed = Table.TransformColumnTypes(Headers, {{{type_list}}}, "en-US")\n'
        "in\n"
        "    Typed"
    )
    out += [f"\tpartition {name} = m", "\t\tmode: import", "\t\tsource =", _indent(m, 4), "",
            "\tannotation PBI_ResultType = Table", ""]
    return "\n".join(out)


def build_semantic_model(repo_path: str) -> None:
    defs = SM_DIR / "definition"
    write_platform(SM_DIR, "SemanticModel")
    write_json(SM_DIR / "definition.pbism", {
        "$schema": f"{SCHEMA}/item/semanticModel/definitionProperties/1.0.0/schema.json",
        "version": "4.2", "settings": {}})
    write(defs / "database.tmdl", "database\n\tcompatibilityLevel: 1600\n\n")
    write(defs / "model.tmdl", "\n".join([
        "model Model",
        "\tculture: en-GB",
        "\tdefaultPowerBIDataSourceVersion: powerBI_V3",
        "\tdiscourageImplicitMeasures",
        "\tsourceQueryCulture: en-GB",
        "\tdataAccessOptions",
        "\t\tlegacyRedirects",
        "\t\treturnErrorValuesAsNull",
        "",
        "annotation __PBI_TimeIntelligenceEnabled = 0",
        "",
        f"annotation PBI_QueryOrder = {json.dumps(['RepoPath'] + TABLES)}",
        "",
        *[f"ref table {t}" for t in TABLES],
        "",
    ]))
    write(defs / "expressions.tmdl", "\n".join([
        "/// owner/repository/branch/folder on GitHub that holds the dashboard CSVs (ends with a slash)",
        f'expression RepoPath = "{repo_path}" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]',
        f"\tlineageTag: {tag('RepoPath')}",
        "",
        "\tannotation PBI_ResultType = Text",
        "",
    ]))
    rels = []
    for f_tab, f_col, t_tab, t_col in RELATIONSHIPS:
        rels += [f"relationship {tag('rel', f_tab, t_tab)}", f"\tfromColumn: {f_tab}.{f_col}",
                 f"\ttoColumn: {t_tab}.{t_col}", ""]
    write(defs / "relationships.tmdl", "\n".join(rels))

    for t in TABLES:
        csv = ROOT / "data" / "powerbi" / f"{t}.csv"
        write(defs / "tables" / f"{t}.tmdl", table_tmdl(t, _column_types(csv)))


# ── Report (PBIR) ─────────────────────────────────────────────────────────────

def lit(value) -> dict:
    """PBIR literal: strings are single-quoted, numbers carry a D suffix, booleans lowercase."""
    if isinstance(value, bool):
        v = "true" if value else "false"
    elif isinstance(value, (int, float)):
        v = f"{value}D"
    else:
        v = "'" + str(value).replace("'", "''") + "'"
    return {"expr": {"Literal": {"Value": v}}}


def color(hex_: str) -> dict:
    return {"solid": {"color": lit(hex_)}}


def col(entity: str, prop: str) -> dict:
    return {"Column": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}


def meas(entity: str, prop: str) -> dict:
    return {"Measure": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}


def ref(field: dict) -> str:
    inner = field.get("Column") or field.get("Measure")
    return f"{inner['Expression']['SourceRef']['Entity']}.{inner['Property']}"


def proj(field: dict, display: str | None = None, active: bool = False) -> dict:
    p = {"field": field, "queryRef": ref(field),
         "nativeQueryRef": display or (field.get("Column") or field.get("Measure"))["Property"]}
    if display:
        p["displayName"] = display
    if active:
        p["active"] = True
    return p


class Page:
    def __init__(self, name: str, display: str, title: str, subtitle: str):
        self.name, self.display = name, display
        self.visuals: list[dict] = []
        self.z = 0
        self.textbox(24, 12, 1232, 64, [
            [{"value": title, "textStyle": {"fontWeight": "bold", "fontSize": "20pt", "color": INK}}],
            [{"value": subtitle, "textStyle": {"fontSize": "10pt", "color": INK_2}}],
        ], name="header")

    # ── containers ─────────────────────────────────────────────────────────────
    def _add(self, vname: str, x, y, w, h, visual: dict, title: str | None = None) -> None:
        self.z += 1000
        container = {
            "$schema": VISUAL_SCHEMA,
            "name": f"{self.name}_{vname}"[:50],
            "position": {"x": x, "y": y, "z": self.z, "height": h, "width": w, "tabOrder": self.z},
            "visual": visual,
        }
        if title is not None:
            visual.setdefault("visualContainerObjects", {})["title"] = [{"properties": {
                "show": lit(True), "text": lit(title), "fontSize": lit(11), "bold": lit(True),
                "fontColor": color(INK)}}]
        self.visuals.append(container)

    def textbox(self, x, y, w, h, paragraphs: list[list[dict]], name: str) -> None:
        self._add(name, x, y, w, h, {
            "visualType": "textbox",
            "objects": {"general": [{"properties": {"paragraphs": [{"textRuns": runs} for runs in paragraphs]}}]},
            "visualContainerObjects": {"background": [{"properties": {"show": lit(False)}}]},
        })

    def slicer(self, name, x, y, w, field: dict, title: str, h=56) -> None:
        self._add(name, x, y, w, h, {
            "visualType": "slicer",
            "query": {"queryState": {"Values": {"projections": [proj(field, active=True)]}}},
            "objects": {
                "data": [{"properties": {"mode": lit("Dropdown")}}],
                "header": [{"properties": {"show": lit(True), "text": lit(title)}}],
            },
            "drillFilterOtherVisuals": True,
        })

    def card(self, name, x, y, w, h, measure: dict, label: str) -> None:
        self._add(name, x, y, w, h, {
            "visualType": "card",
            "query": {"queryState": {"Values": {"projections": [proj(measure, label)]}}},
            "objects": {
                "labels": [{"properties": {"fontSize": lit(24), "color": color(INK), "labelDisplayUnits": lit(1)}}],
                "categoryLabels": [{"properties": {"show": lit(True), "fontSize": lit(10), "color": color(INK_2)}}],
            },
            "drillFilterOtherVisuals": True,
        })

    def chart(self, name, vtype, x, y, w, h, title, category: dict, values: list[tuple[dict, str]],
              series: dict | None = None, sort: tuple[dict, str] | None = None,
              colors: list[str] | None = None, labels: bool = True) -> None:
        state = {"Category": {"projections": [proj(category, active=True)]},
                 "Y": {"projections": [proj(f, d) for f, d in values]}}
        if series is not None:
            state["Series"] = {"projections": [proj(series)]}
        query = {"queryState": state}
        if sort is not None:
            query["sortDefinition"] = {"sort": [{"field": sort[0], "direction": sort[1]}], "isDefaultSort": True}
        objects = {"legend": [{"properties": {"show": lit(series is not None or len(values) > 1),
                                              "position": lit("Top")}}]}
        if labels:
            objects["labels"] = [{"properties": {"show": lit(True), "color": color(INK_2), "fontSize": lit(8)}}]
        if colors:
            objects["dataPoint"] = [
                {"properties": {"fill": color(c)}, "selector": {"metadata": ref(f)}}
                for (f, _), c in zip(values, colors)]
        self._add(name, x, y, w, h, {"visualType": vtype, "query": query, "objects": objects,
                                     "drillFilterOtherVisuals": True}, title)

    def table(self, name, x, y, w, h, title, fields: list[tuple[dict, str]], sort: tuple[dict, str]) -> None:
        self._add(name, x, y, w, h, {
            "visualType": "tableEx",
            "query": {"queryState": {"Values": {"projections": [proj(f, d) for f, d in fields]}},
                      "sortDefinition": {"sort": [{"field": sort[0], "direction": sort[1]}],
                                         "isDefaultSort": True}},
            "drillFilterOtherVisuals": True,
        }, title)

    def write(self, pages_dir: Path) -> None:
        write_json(pages_dir / self.name / "page.json", {
            "$schema": f"{SCHEMA}/item/report/definition/page/2.1.0/schema.json",
            "name": self.name, "displayName": self.display, "displayOption": "FitToPage",
            "height": 720, "width": 1280,
            "objects": {"background": [{"properties": {"color": color(PAGE_BG), "transparency": lit(0)}}]},
        })
        for v in self.visuals:
            write_json(pages_dir / self.name / "visuals" / v["name"] / "visual.json", v)


def build_pages() -> list[Page]:
    crime, person, bench = "fact_crimes", "dim_person", "fact_benchmark"
    pages = []

    p = Page("overview", "Case file", "SQL Murder Mystery: the case file",
             "Eight source tables from a fictional city, loaded through a serverless AWS pipeline.")
    kpis = [(meas("source_tables", "Source Rows"), "Source rows"), (meas(crime, "Crimes"), "Crime reports"),
            (meas(person, "People"), "People"), (meas("fact_event_checkins", "Event Check-ins"), "Event check-ins"),
            (meas("fact_gym_checkins", "Gym Check-ins"), "Gym check-ins")]
    w = (1232 - 4 * 16) / 5
    for i, (m, label) in enumerate(kpis):
        p.card(f"kpi{i}", 24 + i * (w + 16), 88, w, 92, m, label)
    p.chart("monthly", "lineChart", 24, 196, 760, 250, "Crime reports per month",
            col("dim_date", "year_month"), [(meas(crime, "Crimes"), "Crimes")], labels=False,
            sort=(col("dim_date", "year_month"), "Ascending"))
    p.chart("types", "clusteredBarChart", 800, 196, 456, 250, "Crime reports by type",
            col(crime, "crime_type"), [(meas(crime, "Crimes"), "Crimes")], sort=(meas(crime, "Crimes"), "Descending"))
    p.chart("tables", "clusteredBarChart", 24, 462, 760, 242, "Rows in each source table",
            col("source_tables", "table_name"), [(meas("source_tables", "Source Rows"), "Rows")],
            sort=(meas("source_tables", "Source Rows"), "Descending"))
    p.chart("cities", "clusteredBarChart", 800, 462, 456, 242, "Crime reports by city (scroll)",
            col(crime, "city"), [(meas(crime, "Crimes"), "Crimes")], sort=(meas(crime, "Crimes"), "Descending"))
    pages.append(p)

    p = Page("investigation", "Investigation", "How the clues narrow the suspects",
             "Each bar applies one more clue from the witness and suspect interviews. Spoiler: this page shows the answer.")
    for name, x, title, measure in [
        ("killer", 24, "Finding the killer: people left after each clue", "Killer Suspects"),
        ("organiser", 648, "Finding the organiser: people left after each clue", "Organiser Suspects")]:
        p.chart(name, "clusteredBarChart", x, 88, 608, 330, title, col("clue_steps", "step"),
                [(meas("clue_steps", measure), "People left")], sort=(col("clue_steps", "step"), "Ascending"),
                colors=[BLUE if name == "killer" else ORANGE])
    p.table("culprits", 24, 434, 1232, 160, "The two people who match every clue",
            [(col(person, c), label) for c, label in [
                ("case_role", "Role"), ("person_name", "Name"), ("gender", "Gender"), ("age", "Age"),
                ("height_in", "Height (in)"), ("hair_color", "Hair"), ("car_make", "Car make"),
                ("car_model", "Car model"), ("gym_status", "Gym status"), ("annual_income", "Income")]]
            + [(meas(person, "Culprits"), "Match")], sort=(col(person, "case_role"), "Ascending"))
    pages.append(p)

    p = Page("people", "People", "Who lives here", "Income is missing for about a quarter of people, so averages cover known incomes only.")
    p.slicer("s_gender", 24, 84, 200, col(person, "gender"), "Gender")
    p.slicer("s_age", 236, 84, 200, col(person, "age_group"), "Age group")
    p.slicer("s_gym", 448, 84, 200, col(person, "gym_status"), "Gym status")
    p.card("people", 664, 76, 188, 76, meas(person, "People"), "People")
    p.card("income", 866, 76, 188, 76, meas(person, "Average Income"), "Average income")
    p.card("coverage", 1068, 76, 188, 76, meas(person, "Income Coverage %"), "Income known")
    p.chart("age", "clusteredColumnChart", 24, 168, 608, 260, "People by age group", col(person, "age_group"),
            [(meas(person, "People"), "People")], sort=(col(person, "age_group"), "Ascending"))
    p.chart("age_income", "clusteredColumnChart", 648, 168, 608, 260, "Average income by age group",
            col(person, "age_group"), [(meas(person, "Average Income"), "Average income")],
            sort=(col(person, "age_group"), "Ascending"), colors=[AQUA])
    p.chart("cars", "clusteredBarChart", 24, 444, 608, 260, "People by car make (scroll)", col(person, "car_make"),
            [(meas(person, "People"), "People")], sort=(meas(person, "People"), "Descending"))
    p.chart("activity", "lineChart", 648, 444, 608, 260, "Event and gym check-ins per month",
            col("dim_date", "year_month"), [(meas("fact_event_checkins", "Event Check-ins"), "Events"),
                                            (meas("fact_gym_checkins", "Gym Check-ins"), "Gym")],
            sort=(col("dim_date", "year_month"), "Ascending"), colors=[BLUE, ORANGE], labels=False)
    pages.append(p)

    p = Page("benchmark", "Pipeline benchmark", "AWS pipeline benchmark: plain against gzip",
             "24 runs in eu-north-1 on 28 December 2026. Medians of three runs. Larger sets are synthetic. "
             "These are Athena results, not Redshift.")
    size, enc = col(bench, "workload"), col(bench, "encoding")
    for i, (m, label) in enumerate([
        ("Benchmark Runs", "Runs"), ("Correct Runs %", "Correct answers"),
        ("Median Athena (s)", "Median Athena time (s)"),
        ("Original Data Scan Reduction %", "Less data scanned (original set)")]):
        p.card(f"kpi{i}", 24 + i * 312, 88, 296, 92, meas(bench, m), label)
    for name, x, y, title, measure in [
        ("e2e", 24, 196, "Upload to result, seconds", "Median End-to-end (s)"),
        ("scan", 648, 196, "Data scanned by Athena, MB", "Median Scanned (MB)"),
        ("rate", 24, 456, "Rows processed per second", "Median Rows per Second")]:
        p.chart(name, "clusteredColumnChart", x, y, 608, 248, title, size, [(meas(bench, measure), measure)],
                series=enc, sort=(size, "Ascending"))
    p.chart("saving", "clusteredColumnChart", 648, 456, 608, 248, "Scan reduction from gzip", size,
            [(meas(bench, "Gzip Scan Reduction %"), "Scan reduction")], sort=(size, "Ascending"), colors=[AQUA])
    pages.append(p)

    p = Page("notes", "Notes", "About this dashboard", "Sources, definitions and limits.")
    bullets = [
        ("Source. ", "SQL Murder Mystery by Joon Park and Cathy He, Northwestern University Knight Lab. "
                     "Content is CC BY-SA 4.0. All people and events are fictional."),
        ("Suspects. ", "Each step keeps only the people who match that clue and every earlier clue."),
        ("Missing data. ", "5 people have no licence record and 2,497 have no income record. They stay in the counts."),
        ("Upload to result. ", "From the S3 upload event until SNS accepts the checked answer."),
        ("Compression. ", "Gzip reduced data scanned but did not make the pipeline faster. Synthetic rows repeat, "
                          "so they compress better than real data. The original set is the fairer guide."),
        ("Sample size. ", "Three runs per group is a pilot, so small timing differences are not meaningful."),
    ]
    p.textbox(24, 100, 1232, 520, [
        [{"value": head, "textStyle": {"fontWeight": "bold", "fontSize": "11pt"}},
         {"value": body, "textStyle": {"fontSize": "11pt"}}] for head, body in bullets
    ], name="notes_body")
    pages.append(p)
    return pages


THEME = {
    "name": "SQL Murder Mystery",
    "dataColors": [BLUE, ORANGE, AQUA, "#eda100", "#e87ba4", "#008300", "#4a3aa7", "#e34948"],
    "background": "#FFFFFF",
    "foreground": INK,
    "tableAccent": BLUE,
}


def build_report() -> None:
    write_platform(RPT_DIR, "Report")
    write_json(RPT_DIR / "definition.pbir", {
        "$schema": f"{SCHEMA}/item/report/definitionProperties/2.0.0/schema.json",
        "version": "4.0",
        "datasetReference": {"byPath": {"path": f"../{NAME}.SemanticModel"}},
    })
    defs = RPT_DIR / "definition"
    write_json(defs / "version.json", {
        "$schema": f"{SCHEMA}/item/report/definition/versionMetadata/1.0.0/schema.json", "version": "2.0.0"})
    version_at_import = {"visual": "1.8.95", "report": "2.0.95", "page": "1.3.95"}
    write_json(defs / "report.json", {
        "$schema": f"{SCHEMA}/item/report/definition/report/3.3.0/schema.json",
        "themeCollection": {
            "baseTheme": {"name": "CY24SU10", "reportVersionAtImport": version_at_import, "type": "SharedResources"},
            "customTheme": {"name": "SQLMurderMysteryTheme.json", "reportVersionAtImport": version_at_import,
                            "type": "RegisteredResources"},
        },
        "objects": {"section": [{"properties": {"verticalAlignment": lit("Top")}}]},
        "resourcePackages": [
            {"name": "SharedResources", "type": "SharedResources",
             "items": [{"name": "CY24SU10", "path": "BaseThemes/CY24SU10.json", "type": "BaseTheme"}]},
            {"name": "RegisteredResources", "type": "RegisteredResources",
             "items": [{"name": "SQLMurderMysteryTheme.json", "path": "SQLMurderMysteryTheme.json", "type": "CustomTheme"}]},
        ],
        "settings": {"useStylableVisualContainerHeader": True, "exportDataMode": "AllowSummarized",
                     "defaultDrillFilterOtherVisuals": True, "allowChangeFilterTypes": True,
                     "useEnhancedTooltips": True, "useDefaultAggregateDisplayName": True},
    })
    base_theme = HERE / "assets" / "CY24SU10.json"
    shutil.copyfile(base_theme, RPT_DIR / "StaticResources" / "SharedResources" / "BaseThemes" / "CY24SU10.json")
    write_json(RPT_DIR / "StaticResources" / "RegisteredResources" / "SQLMurderMysteryTheme.json", THEME)

    pages = build_pages()
    write_json(defs / "pages" / "pages.json", {
        "$schema": f"{SCHEMA}/item/report/definition/pagesMetadata/1.1.0/schema.json",
        "pageOrder": [p.name for p in pages], "activePageName": pages[0].name})
    for p in pages:
        p.write(defs / "pages")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="hirishikesh/sql-murder-mystery-aws-pipeline")
    ap.add_argument("--branch", default="main")
    args = ap.parse_args()

    for d in (SM_DIR / "definition", RPT_DIR / "definition"):
        if d.exists():
            shutil.rmtree(d)
    (RPT_DIR / "StaticResources" / "SharedResources" / "BaseThemes").mkdir(parents=True, exist_ok=True)

    write_json(HERE / f"{NAME}.pbip", {
        "$schema": f"{SCHEMA}/pbip/pbipProperties/1.0.0/schema.json",
        "version": "1.0",
        "artifacts": [{"report": {"path": f"{NAME}.Report"}}],
        "settings": {"enableAutoRecovery": True},
    })
    build_semantic_model(f"{args.repo}/{args.branch}/data/powerbi/")
    build_report()
    print(f"wrote {HERE / (NAME + '.pbip')}")


if __name__ == "__main__":
    main()
