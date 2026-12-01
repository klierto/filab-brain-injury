import argparse
import csv
import glob
import os
import sys
import time

RENAME = {"subect_id": "subject_id"}
NUMERIC = {"age", "length_stay"}


def posix(path):
    return path.replace("\\", "/")


def is_time(name):
    return name.endswith("_base") and "time" in name


def raw_header(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return next(csv.reader([fh.readline().rstrip("\r\n")]))


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def convert(con, src_csv, dst):
    raw = raw_header(src_csv)
    rel = f"read_csv('{posix(src_csv)}', header=true, delim=',', all_varchar=true, quote='\"', escape='\"')"
    duck = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()]
    if len(duck) != len(raw):
        raise SystemExit(f"{os.path.basename(src_csv)}: {len(raw)} header fields but {len(duck)} columns read")
    keep, dropped, numeric = [], [], []
    for name_raw, name_duck in zip(raw, duck):
        name = name_raw.strip()
        if not name:
            dropped.append(name_duck)
            continue
        out = RENAME.get(name, name)
        if is_time(out) or out in NUMERIC:
            keep.append(f"TRY_CAST(NULLIF(trim({quote(name_duck)}), '') AS DOUBLE) AS {quote(out)}")
            numeric.append((out, name_duck))
        else:
            keep.append(f"NULLIF({quote(name_duck)}, '') AS {quote(out)}")
    checks = [f"count(*)"]
    checks += [f"count(*) FILTER (WHERE NULLIF(trim({quote(d)}), '') IS NOT NULL AND TRY_CAST(trim({quote(d)}) AS DOUBLE) IS NULL)"
               for _, d in numeric]
    checks += [f"count(*) FILTER (WHERE NULLIF(trim({quote(d)}), '') IS NOT NULL)" for d in dropped]
    res = con.execute(f"SELECT {', '.join(checks)} FROM {rel}").fetchone()
    n, fails, extra = res[0], res[1:1 + len(numeric)], res[1 + len(numeric):]
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        open(tmp, "wb").close()
    con.execute(f"COPY (SELECT {', '.join(keep)} FROM {rel}) TO '{posix(tmp)}' (FORMAT parquet, COMPRESSION zstd)")
    os.replace(tmp, dst)
    bad = ", ".join(f"{o} {k}" for (o, _), k in zip(numeric, fails) if k)
    extra_txt = ", ".join(f"dropped empty-header column with {k} non-empty values" for k in extra)
    return n, bad, extra_txt, len(numeric)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="the JinhuaNSICU data folder with the 18 CSV files")
    ap.add_argument("--out", required=True, help="output folder; tables go to <out>/jinhua/")
    ap.add_argument("--tables", help="comma-separated table names (default: every CSV in --src)")
    ap.add_argument("--memory", default="1500MB")
    args = ap.parse_args()
    import duckdb
    src = os.path.expanduser(args.src)
    files = sorted(glob.glob(os.path.join(src, "*.csv")))
    if not files:
        raise SystemExit(f"no CSV files in {src}")
    want = {t.strip().lower() for t in args.tables.split(",")} if args.tables else None
    out = os.path.join(os.path.expanduser(args.out), "jinhua")
    os.makedirs(out, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET threads=2; SET memory_limit='{args.memory}'; SET preserve_insertion_order=false")
    try:
        from mimic_local import spill_dir
        con.execute(f"SET temp_directory='{spill_dir()}'")
    except Exception:
        pass
    done = 0
    for f in files:
        table = os.path.splitext(os.path.basename(f))[0].lower()
        if want and table not in want:
            continue
        dst = os.path.join(out, f"{table}.parquet")
        if os.path.exists(dst):
            print(f"  {table}: already converted", flush=True)
            done += 1
            continue
        t0 = time.time()
        n, bad, extra, k = convert(con, f, dst)
        note = "; ".join(x for x in (f"cast failures: {bad}" if bad else "", extra) if x)
        print(f"  {table}: {n} rows, {k} numeric columns, {time.time() - t0:.1f} s" + (f" ({note})" if note else ""), flush=True)
        done += 1
    total = len(want) if want else len(files)
    print("Jinhua: all done" if done == total else f"Jinhua: {done} of {total} tables done", flush=True)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
