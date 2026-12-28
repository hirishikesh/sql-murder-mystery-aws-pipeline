"""Local SQLite correctness checks. These are not AWS measurements."""

import argparse
import csv
import gzip
import io
import json
import sqlite3
from pathlib import Path

from backends import physical, query, verify
from model import COLUMNS, NUMERIC, SIZES, transform

ROOT = Path(__file__).resolve().parent


def validate(blob, run):
    db = sqlite3.connect(":memory:")

    def load(table, payload, ext):
        if ext.endswith(".gz"):
            payload = gzip.decompress(payload)
        cols = COLUMNS[table]
        ddl = ",".join(k + (" INTEGER" if k in NUMERIC else " TEXT") for k in cols)
        table = physical(run, table)
        db.execute("CREATE TABLE " + table + " (" + ddl + ")")
        rows = csv.reader(
            io.TextIOWrapper(io.BytesIO(payload), encoding="utf8"),
            delimiter="\t",
            quoting=csv.QUOTE_NONE,
        )
        db.executemany(
            "INSERT INTO " + table + " VALUES (" + ",".join("?" for _ in cols) + ")", rows
        )

    m = transform(blob, run, load)
    actual = {
        t: db.execute("SELECT count(*) FROM " + physical(run, t)).fetchone()[0] for t in COLUMNS
    }
    sql = query(run)
    answers = db.execute(sql).fetchall()
    if actual != m["counts"] or len(answers) != 1:
        raise ValueError((actual, answers))
    verified = verify(list(answers[0]), actual)
    db.close()
    return dict(
        engine="SQLite local validation",
        workload=run.split("_")[0],
        variant=run.split("_")[1],
        rows=m["input_rows"],
        table_rows=actual,
        serialized_bytes=m["output_bytes"],
        solution=verified["answer"],
        hashes=m["hashes"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    results = []
    for label in SIZES:
        blob = (args.directory / (label + ".zip")).read_bytes()
        for variant in ("plain", "gzip"):
            result = validate(blob, label + "_" + variant + "_1")
            if variant == "gzip" and results[-1]["hashes"] != result["hashes"]:
                raise ValueError("Variants differ")
            results.append(result)
            print(
                label,
                variant,
                result["rows"],
                result["serialized_bytes"],
                result["solution"],
                flush=True,
            )
    (ROOT / "local-validation.json").write_text(json.dumps(results, indent=2))
