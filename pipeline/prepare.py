"""Acquire the pinned public database, verify the puzzle, then prepare local inputs."""

import argparse
import json
import sqlite3
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path

import pandas as pd

from model import SIZES, SOURCE, digest

URL = "https://raw.githubusercontent.com/NUKnightLab/sql-mysteries/master/sql-murder-mystery.db"
SHA = "b8a9e0ff65c73fb790544240805309dd938ff2bd6993ec0e671e4a4c228e740b"


def extract(db, out):
    if not db.exists():
        db.write_bytes(urllib.request.urlopen(URL, timeout=45).read())
    if digest(db.read_bytes()) != SHA:
        raise ValueError("Unexpected upstream snapshot")
    cx = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    cx.execute("PRAGMA trusted_schema=OFF")
    frames = {t: pd.read_sql_query("SELECT * FROM " + t, cx).astype(str) for t in SOURCE}
    fk = Counter(f"{t} -> {parent}" for t, _, parent, _ in cx.execute("pragma foreign_key_check"))
    if fk != {"person -> income": 2497, "person -> drivers_license": 5}:
        raise ValueError(fk)
    info = dict(sha256=SHA, rows={t: len(df) for t, df in frames.items()}, unmatched=dict(fk))
    for name in ("Jeremy Bowers", "Miranda Priestly"):
        check = sqlite3.connect(":memory:")
        cx.backup(check)
        check.execute("INSERT INTO solution VALUES(1,?)", (name,))
        info[name] = check.execute("SELECT value FROM solution").fetchone()[0]
        check.close()
    cx.close()
    book = out / "source.xlsx"
    with pd.ExcelWriter(book, engine="openpyxl") as writer:
        for key, df in frames.items():
            df.to_excel(writer, sheet_name=key, index=False)
    read = pd.read_excel(book, engine="openpyxl", sheet_name=None, dtype=str, keep_default_na=False)
    for key, data in read.items():
        pd.testing.assert_frame_equal(data, frames[key])
    (out / "source-audit.json").write_text(json.dumps(info, indent=2))
    print(json.dumps(info))
    return read


def synthetic(src, n):
    # Keep the actual evidence, but generate all unrelated relationships afresh.
    p = src["person"]
    p = p[p.id.isin(["14887", "16371", "67318", "99716"])]
    d = src["drivers_license"]
    f = src["facebook_event_checkin"]
    m = src["get_fit_now_member"]
    m = m[m.person_id.isin(p.id)]
    c = src["get_fit_now_check_in"]
    r = src["crime_scene_report"]
    i = src["interview"]
    inc = src["income"]
    data = {
        "crime_scene_report": r[
            (r.date == "20180115") & (r.type == "murder") & (r.city == "SQL City")
        ],
        "person": p,
        "drivers_license": d[d.id.isin(p.license_id)],
        "interview": i[i.person_id.isin(p.id)],
        "income": inc[inc.ssn.isin(p.ssn)],
        "facebook_event_checkin": f[f.person_id.isin(p.id)],
        "get_fit_now_member": m,
        "get_fit_now_check_in": c[c.membership_id.isin(m.id)],
    }
    # Replace missing optional income records for synthetic witnesses only.
    miss = sorted(set(p.ssn) - set(data["income"].ssn))
    if miss:
        data["income"] = pd.concat(
            [
                data["income"],
                pd.DataFrame([(s, "50000") for s in miss], columns=["ssn", "annual_income"]),
            ]
        )
    groups, remainder = divmod(n - sum(map(len, data.values())), 6)
    ids = range(1000000, 1000000 + groups)
    people = [str(j) for j in ids]
    names = ["Synthetic " + x for x in people]
    ssn = ["S" + x for x in people]
    card = ["G" + x for x in people]
    additions = {
        "person": [people, names, people, 10, "Synthetic Road", ssn],
        "income": [ssn, 50000],
        "drivers_license": [people, 30, 70, "brown", "brown", "male", "TEST", "Fictional", "A"],
        "get_fit_now_member": [card, people, names, 20161201, "silver"],
        "get_fit_now_check_in": [card, 20180109, 800, 930],
        "facebook_event_checkin": [people, 900000, "Control event", 20171205],
    }
    for table, values in additions.items():
        data[table] = pd.concat(
            [data[table], pd.DataFrame(dict(zip(SOURCE[table].split(), values, strict=False)))],
            ignore_index=True,
        ).astype(str)
    extra = [(people[k], "Control interview") for k in range(remainder)]
    data["interview"] = pd.concat(
        [data["interview"], pd.DataFrame(extra, columns=["person_id", "transcript"])]
    )
    for child, field, parent, pk in [
        ("person", "license_id", "drivers_license", "id"),
        ("person", "ssn", "income", "ssn"),
        ("get_fit_now_check_in", "membership_id", "get_fit_now_member", "id"),
    ] + [
        (t, "person_id", "person", "id")
        for t in ("facebook_event_checkin", "interview", "get_fit_now_member")
    ]:
        if not data[parent][pk].is_unique or not data[child][field].isin(data[parent][pk]).all():
            raise ValueError((child, field))
    return data


def main(db, out):
    out.mkdir(parents=True, exist_ok=True)
    src = extract(db, out)
    for label, n in SIZES.items():
        data = src if label == "original" else synthetic(src, n)
        if sum(map(len, data.values())) != n:
            raise ValueError(sum(map(len, data.values())))
        with zipfile.ZipFile(
            out / (label + ".zip"), "w", zipfile.ZIP_DEFLATED, compresslevel=2
        ) as z:
            for table in SOURCE:
                csv = data[table].to_csv(index=False, lineterminator="\n").encode()
                z.writestr(table + ".csv", csv)
                if label == "original":
                    (out / (table + ".csv")).write_bytes(csv)
        print(label, n, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("private"))
    parser.add_argument("--db", type=Path, default=Path("private/source.db"))
    args = parser.parse_args()
    main(args.db, args.out)
