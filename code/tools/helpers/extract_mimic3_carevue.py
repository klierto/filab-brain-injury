import argparse
import os
import re
import time

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
DEFAULT_OUT = os.path.join(os.environ.get("FILAB_DATA_DIR", os.path.join(REPO_ROOT, "data")), "carevue", "parquet")


WHOLE = {("hosp", "patients"): "PATIENTS", ("hosp", "admissions"): "ADMISSIONS", ("hosp", "d_labitems"): "D_LABITEMS",
         ("icu", "icustays"): "ICUSTAYS", ("icu", "d_items"): "D_ITEMS"}
FILTERED = {("icu", "chartevents"): ("CHARTEVENTS", "chart_items"), ("hosp", "labevents"): ("LABEVENTS", "lab_items"),
            ("icu", "inputevents_cv"): ("INPUTEVENTS_CV", "input_items")}
INT = re.compile(r"^(row_id|subject_id|hadm_id|icustay_id|itemid|cgid|orderid|linkorderid|hospital_expire_flag|"
                 r"expire_flag|warning|error|has_chartevents_data|first_wardid|last_wardid)$")
NUM = re.compile(r"^(valuenum|amount|rate|originalamount|originalrate|los)$")
TIME = re.compile(r"(time$|^dob$|^dod)")


def expr(col):
    lc, q = col.lower(), f'"{col}"'
    for pattern, typ in ((INT, "BIGINT"), (NUM, "DOUBLE"), (TIME, "TIMESTAMP")):
        if pattern.search(lc):
            return f"TRY_CAST(NULLIF({q}, '') AS {typ}) AS {lc}"
    return f"{q} AS {lc}"


def ids(text):
    out = [x.strip() for x in (text or "").split(",") if x.strip()]
    if any(not x.isdigit() for x in out):
        raise SystemExit("itemids must be integers")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="folder with the CareVue subset's csv.gz files")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--chart-items", default="")
    ap.add_argument("--lab-items", default="")
    ap.add_argument("--input-items", default="")
    a = ap.parse_args()
    import duckdb
    src, out = os.path.expanduser(a.src), os.path.expanduser(a.out)
    con = duckdb.connect()
    con.execute("SET memory_limit='2GB'; SET threads=2; SET preserve_insertion_order=false")
    jobs = [(k, v, None) for k, v in WHOLE.items()] + [(k, v[0], ids(getattr(a, v[1]))) for k, v in FILTERED.items()]
    for (mod, tab), name, items in jobs:
        f = os.path.join(src, name + ".csv.gz")
        if not os.path.exists(f) or items == []:
            continue
        t = time.time()
        raw = f"read_csv('{f}', header=true, all_varchar=true, allow_quoted_nulls=false)"
        cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {raw}").fetchall()]
        sel = ", ".join(expr(c) for c in cols)
        where = "" if items is None else "WHERE ITEMID IN (" + ", ".join(f"'{x}'" for x in items) + ")"
        os.makedirs(os.path.join(out, mod), exist_ok=True)
        dst = os.path.join(out, mod, tab + ".parquet")
        con.execute(f"COPY (SELECT {sel} FROM {raw} {where}) TO '{dst}.tmp' (FORMAT PARQUET, COMPRESSION ZSTD)")
        os.replace(dst + ".tmp", dst)
        n = con.execute(f"SELECT count(*) FROM read_parquet('{dst}')").fetchone()[0]
        print(f"{mod}.{tab} rows {n} {time.time() - t:.0f} s", flush=True)
    print("done")


if __name__ == "__main__":
    main()
