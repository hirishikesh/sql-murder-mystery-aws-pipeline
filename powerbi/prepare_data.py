"""Build the dashboard CSVs in data/powerbi/ from the source tables and the benchmark results.

Run pipeline/prepare.py first, so that pipeline/private/ holds the eight source CSVs.

Usage:
    python powerbi/prepare_data.py --source pipeline/private
"""
import argparse
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "powerbi"
AGE_BINS = [17, 24, 34, 44, 54, 64, 74, 200]
AGE_LABELS = ["18-24", "25-34", "35-44", "45-54", "55-64", "65-74", "75+"]
WORKLOADS = {"10k": ("10K", 1), "original": ("Original (56.6K)", 2), "100k": ("100K", 3), "1m": ("1M", 4)}


def iso(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series.astype(str), format="%Y%m%d").dt.strftime("%Y-%m-%d")


def funnel(case: str, people: pd.DataFrame, steps: list) -> list[dict]:
    """Apply each clue in turn and record how many people are still suspects."""
    rows = []
    for order, (label, keep) in enumerate(steps, 1):
        people = people[keep(people)]
        rows.append(dict(case=case, step_order=order, step=f"{order}. {label}", remaining=len(people)))
    return rows, people


def main(source: Path) -> None:
    src = {p: pd.read_csv(source / f"{p}.csv") for p in (
        "crime_scene_report", "drivers_license", "facebook_event_checkin", "get_fit_now_check_in",
        "get_fit_now_member", "income", "interview", "person")}
    OUT.mkdir(parents=True, exist_ok=True)

    crimes = src["crime_scene_report"]
    fact_crimes = pd.DataFrame({"crime_id": range(1, len(crimes) + 1), "date": iso(crimes["date"]),
                                "crime_type": crimes["type"].str.capitalize(), "city": crimes["city"]})

    events = src["facebook_event_checkin"]
    names = events["event_name"].fillna("").str.strip()
    fact_events = pd.DataFrame({"person_id": events["person_id"], "date": iso(events["date"]),
                                "event_name": names.where(names != "", "[missing]")})

    members = src["get_fit_now_member"].rename(columns={"id": "membership_id"})
    gym = src["get_fit_now_check_in"].merge(members[["membership_id", "person_id"]], on="membership_id",
                                            validate="many_to_one")
    fact_gym = pd.DataFrame({"person_id": gym["person_id"], "date": iso(gym["check_in_date"])})

    people = (src["person"]
              .merge(src["drivers_license"].rename(columns={"id": "license_id"}), on="license_id", how="left",
                     validate="many_to_one")
              .merge(src["income"], on="ssn", how="left", validate="many_to_one")
              .merge(members[["membership_id", "person_id", "membership_status"]], left_on="id",
                     right_on="person_id", how="left", validate="one_to_one"))
    assert len(people) == len(src["person"])

    jan9 = set(gym.loc[gym["check_in_date"] == 20180109, "person_id"])
    concert = events[(events["event_name"] == "SQL Symphony Concert") & events["date"].between(20171201, 20171231)]
    concert = set(concert["person_id"].value_counts().loc[lambda n: n == 3].index)
    killer_steps, killer = funnel("Killer", people, [
        ("Gym members", lambda d: d["membership_id"].notna()),
        ("Membership starts 48Z", lambda d: d["membership_id"].str.startswith("48Z")),
        ("Gold status", lambda d: d["membership_status"] == "gold"),
        ("At the gym on 9 Jan 2018", lambda d: d["id"].isin(jan9)),
        ("Number plate has H42W", lambda d: d["plate_number"].str.contains("H42W", na=False)),
    ])
    boss_steps, boss = funnel("Organiser", people, [
        ("Women with a licence", lambda d: d["gender"] == "female"),
        ("Red hair", lambda d: d["hair_color"] == "red"),
        ("65 to 67 inches tall", lambda d: d["height"].between(65, 67)),
        ("Drives a Tesla Model S", lambda d: (d["car_make"] == "Tesla") & (d["car_model"] == "Model S")),
        ("At the concert three times", lambda d: d["id"].isin(concert)),
    ])
    assert killer["name"].tolist() == ["Jeremy Bowers"] and boss["name"].tolist() == ["Miranda Priestly"]

    role = pd.Series("Other", index=people.index)
    role[killer.index], role[boss.index] = "Killer", "Organiser"
    dim_person = pd.DataFrame({
        "person_id": people["id"], "person_name": people["name"], "case_role": role,
        "gender": people["gender"].str.capitalize(), "age": people["age"].astype("Int64"),
        "age_group": pd.cut(people["age"], AGE_BINS, labels=AGE_LABELS).astype(object),
        "hair_color": people["hair_color"].str.capitalize(), "height_in": people["height"].astype("Int64"),
        "car_make": people["car_make"], "car_model": people["car_model"],
        "annual_income": people["annual_income"].astype("Int64"),
        "gym_status": people["membership_status"].str.capitalize().fillna("Not a member")})

    dates = pd.date_range("2017-01-01", "2018-12-31")
    dim_date = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "year": dates.year,
                             "year_month": dates.strftime("%Y-%m")})

    table_rows = pd.DataFrame({"table_name": list(src), "row_count": [len(d) for d in src.values()]})
    assert table_rows["row_count"].sum() == 56649

    runs = pd.read_csv(ROOT / "pipeline" / "results" / "athena-trials.csv")
    fact_benchmark = pd.DataFrame({
        "run": runs["run"], "workload": runs["workload"].map(lambda w: WORKLOADS[w][0]),
        "workload_order": runs["workload"].map(lambda w: WORKLOADS[w][1]),
        "encoding": runs["variant"].map({"plain": "Plain", "gzip": "Gzip"}), "repeat": runs["repeat"],
        "input_rows": runs["input_rows"], "is_correct": runs["correct"].astype(int),
        "end_to_end_s": (runs["event_to_publish_ms"] / 1000).round(3),
        "transform_s": (runs["transform_write_ms"] / 1000).round(3),
        "athena_s": runs["query_ms"] / 1000, "scanned_mb": (runs["scanned_bytes"] / 1e6).round(3),
        "rows_per_s": runs["rows_per_s"].round(0).astype(int)})
    assert len(fact_benchmark) == 24

    tables = dict(dim_date=dim_date, dim_person=dim_person, fact_crimes=fact_crimes,
                  fact_event_checkins=fact_events, fact_gym_checkins=fact_gym,
                  clue_steps=pd.DataFrame(killer_steps + boss_steps), source_tables=table_rows,
                  fact_benchmark=fact_benchmark)
    for fact in (fact_crimes, fact_events, fact_gym):
        assert fact["date"].isin(dim_date["date"]).all()
    for fact in (fact_events, fact_gym):
        assert fact["person_id"].isin(dim_person["person_id"]).all()
    for name, df in tables.items():
        df.to_csv(OUT / f"{name}.csv", index=False, lineterminator="\n")
        print(f"{name:22}{len(df):>7,} rows")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", type=Path, default=ROOT / "pipeline" / "private")
    main(ap.parse_args().source)
