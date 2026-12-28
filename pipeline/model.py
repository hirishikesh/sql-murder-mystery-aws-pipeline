"""Shared schema and input validation. All analytics use the same column order."""

import csv
import gzip
import hashlib
import io
import re
import time
import zipfile

SOURCE = {
    "crime_scene_report": "date type description city",
    "drivers_license": "id age height eye_color hair_color gender plate_number car_make car_model",
    "facebook_event_checkin": "person_id event_id event_name date",
    "interview": "person_id transcript",
    "get_fit_now_member": "id person_id name membership_start_date membership_status",
    "get_fit_now_check_in": "membership_id check_in_date check_in_time check_out_time",
    "income": "ssn annual_income",
    "person": "id name license_id address_number address_street_name ssn",
}
COLUMNS = {k: v.split() for k, v in SOURCE.items()}
COLUMNS["person"] = (
    "person_id person_name license_id address_number address_street_name ssn".split()
)
COLUMNS["drivers_license"][0] = "license_id"
COLUMNS["get_fit_now_member"][:3] = ["member_id", "person_id", "member_name"]
COLUMNS["facebook_event_checkin"][-1] = "event_date"
COLUMNS["crime_scene_report"][:2] = ["crime_date", "crime_type"]
NUMERIC = set(
    "crime_date license_id age height person_id event_id event_date membership_start_date check_in_date check_in_time check_out_time annual_income address_number".split()
)
EXPECTED = ["Jeremy Bowers", "Miranda Priestly"]
SIZES = {"original": 56649, "10k": 10000, "100k": 100000, "1m": 1000000}
RUN = re.compile(r"(original|10k|100k|1m)_(plain|gzip)_([123])")
LIMIT = 256 * 1024**2


def digest(buf):
    return hashlib.sha256(buf).hexdigest()


def check_run(run):
    if not RUN.fullmatch(run):
        raise ValueError("Run is outside the 24-trial matrix")
    return run.split("_")


def transform(blob, run, sink):
    """Read a bounded CSV bundle, validate all tables, emit canonical TSV."""
    label, variant, _ = check_run(run)
    counts, sizes, hashes = {}, {}, {}
    start = time.perf_counter()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        if (
            sorted(z.namelist()) != sorted(k + ".csv" for k in SOURCE)
            or sum(i.file_size for i in z.infolist()) > LIMIT
        ):
            raise ValueError("Unexpected bundle members or size")
        for table, names in COLUMNS.items():
            buf = io.BytesIO()
            count = 0
            with z.open(table + ".csv") as src:
                rows = csv.reader(io.TextIOWrapper(src, encoding="utf-8", newline=""), strict=True)
                if next(rows) != SOURCE[table].split():
                    raise ValueError("Header mismatch: " + table)
                for row in rows:
                    if len(row) != len(names):
                        raise ValueError("Unexpected row width")
                    fields = []
                    for col, val in zip(names, row, strict=False):
                        val = val.replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
                        if not val and col in {"description", "event_name", "transcript"}:
                            val = "[missing]"
                        if not val or "\x00" in val or val == r"\N":
                            raise ValueError("Empty or invalid field: " + table + "." + col)
                        if col in NUMERIC:
                            val = str(int(val))
                        fields.append(val)
                    buf.write(("\t".join(fields) + "\n").encode())
                    count += 1
            if not count:
                raise ValueError("Empty table: " + table)
            payload = buf.getvalue()
            hashes[table] = digest(payload)
            if variant == "gzip":
                payload = gzip.compress(payload, compresslevel=1, mtime=0)
            sink(table, payload, ".tsv.gz" if variant == "gzip" else ".tsv")
            counts[table], sizes[table] = count, len(payload)
    if sum(counts.values()) != SIZES[label]:
        raise ValueError(f"Wrong input size: {counts}")
    return dict(
        counts=counts,
        input_rows=sum(counts.values()),
        input_bytes=len(blob),
        output_bytes=sum(sizes.values()),
        table_bytes=sizes,
        hashes=hashes,
        transform_write_ms=(time.perf_counter() - start) * 1000,
    )
