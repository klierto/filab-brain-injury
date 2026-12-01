import argparse
import json
import os
import tempfile
import time


B, D, T, DT = "BIGINT", "DOUBLE", "TIMESTAMP", "DATE"
TYPES = {
    ("hosp", "admissions"): dict(subject_id=B, hadm_id=B, admittime=T, dischtime=T, deathtime=T, edregtime=T, edouttime=T,
                                 hospital_expire_flag=B),
    ("hosp", "d_icd_diagnoses"): dict(icd_version=B),
    ("hosp", "d_labitems"): dict(itemid=B),
    ("hosp", "diagnoses_icd"): dict(subject_id=B, hadm_id=B, seq_num=B, icd_version=B),
    ("hosp", "emar"): dict(subject_id=B, hadm_id=B, emar_seq=B, pharmacy_id=B, charttime=T, scheduletime=T, storetime=T),
    ("hosp", "labevents"): dict(labevent_id=B, subject_id=B, hadm_id=B, specimen_id=B, itemid=B, charttime=T, storetime=T,
                                valuenum=D, ref_range_lower=D, ref_range_upper=D),
    ("hosp", "patients"): dict(subject_id=B, anchor_age=B, anchor_year=B, dod=DT),
    ("hosp", "prescriptions"): dict(subject_id=B, hadm_id=B, pharmacy_id=B, poe_seq=B, starttime=T, stoptime=T,
                                    doses_per_24_hrs=D),
    ("icu", "chartevents"): dict(subject_id=B, hadm_id=B, stay_id=B, caregiver_id=B, charttime=T, storetime=T, itemid=B,
                                 valuenum=D, warning=B),
    ("icu", "d_items"): dict(itemid=B, lownormalvalue=D, highnormalvalue=D),
    ("icu", "icustays"): dict(subject_id=B, hadm_id=B, stay_id=B, intime=T, outtime=T, los=D),
    ("icu", "procedureevents"): dict(subject_id=B, hadm_id=B, stay_id=B, caregiver_id=B, starttime=T, endtime=T, storetime=T,
                                     itemid=B, value=D, orderid=B, linkorderid=B, patientweight=D, isopenbag=B,
                                     continueinnextdept=B, originalamount=D, originalrate=D),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="NWICU folder (with data/nw_hosp and data/nw_icu)")
    ap.add_argument("--out", help="folder for the copy (default: parquet/nwicu inside the NWICU folder)")
    ap.add_argument("--tmp", help="DuckDB spill folder (default: duck_tmp in the system temp folder)")
    a = ap.parse_args()
    import duckdb
    src = os.path.expanduser(a.src)
    data = os.path.join(src, "data") if os.path.isdir(os.path.join(src, "data")) else src
    out = os.path.expanduser(a.out) if a.out else os.path.join(os.path.dirname(os.path.normpath(data)), "parquet", "nwicu")
    tmp = os.path.expanduser(a.tmp) if a.tmp else os.path.join(tempfile.gettempdir(), "duck_tmp")
    os.makedirs(out, exist_ok=True)
    os.makedirs(tmp, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET memory_limit='2GB'; SET threads=2; SET preserve_insertion_order=false; SET temp_directory='{tmp}'")
    log_f = os.path.join(out, "_rows.json")
    log = json.load(open(log_f)) if os.path.exists(log_f) else {}
    missing = []
    for (mod, tab), ty in TYPES.items():
        key = f"{mod}.{tab}"
        if key in log:
            continue
        f = os.path.join(data, "nw_" + mod, tab + ".csv.gz")
        if not os.path.exists(f):
            missing.append(key)
            continue
        t = time.time()
        raw = f"read_csv('{f}', header=true, all_varchar=true, allow_quoted_nulls=false)"
        cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {raw}").fetchall()]
        sel = ", ".join(f"TRY_CAST(NULLIF({c}, '') AS {ty[c]}) AS {c}" if c in ty else c for c in cols)
        typed = [c for c in cols if c in ty]
        chk = ", ".join(f"count(*) FILTER (WHERE NULLIF({c}, '') IS NOT NULL AND TRY_CAST({c} AS {ty[c]}) IS NULL)"
                        for c in typed) or "0"
        os.makedirs(os.path.join(out, mod), exist_ok=True)
        dst = os.path.join(out, mod, tab + ".parquet")
        con.execute(f"COPY (SELECT {sel} FROM {raw}) TO '{dst}.tmp' (FORMAT PARQUET, COMPRESSION ZSTD)")
        n = con.execute(f"SELECT count(*) FROM read_parquet('{dst}.tmp')").fetchone()[0]
        bad = con.execute(f"SELECT {chk} FROM {raw}").fetchone()
        os.replace(dst + ".tmp", dst)
        fails = {c: v for c, v in zip(typed, bad) if v}
        log[key] = n
        json.dump(log, open(log_f, "w"))
        print(f"{key} rows {n} cast_failures {fails if fails else 0} {time.time() - t:.0f} s", flush=True)
    print("all NWICU tables done" + (f" (not in the source folder: {', '.join(missing)})" if missing else ""))


if __name__ == "__main__":
    main()
