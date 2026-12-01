import argparse
import codecs
import csv
import glob
import os
import re
import sys
import tempfile
import time

TIME = re.compile(r"(DateTime|Time)$|^(PlanedDate|DaysHospitalStay)$", re.I)
NULLS = "['', 'NA', 'nan', 'NaN']"


def posix(path):
    return path.replace("\\", "/")


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def is_utf8(path, block=1 << 24):
    dec = codecs.getincrementaldecoder("utf-8")()
    with open(path, "rb") as fh:
        try:
            while True:
                b = fh.read(block)
                if not b:
                    dec.decode(b"", final=True)
                    return True
                dec.decode(b)
        except UnicodeDecodeError:
            return False


def reencode(src, work):
    fd, dst = tempfile.mkstemp(prefix="zjpph_", suffix=".csv", dir=work)
    kept = conv = 0
    try:
        with open(src, "rb") as fi, os.fdopen(fd, "wb") as fo:
            for line in fi:
                try:
                    line.decode("utf-8")
                    kept += 1
                    fo.write(line)
                except UnicodeDecodeError:
                    fo.write(line.decode("gb18030").encode("utf-8"))
                    conv += 1
    except BaseException:
        os.remove(dst)
        raise
    return dst, kept, conv


def raw_header(path):
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as fh:
        return next(csv.reader([fh.readline().rstrip("\r\n")]))


def convert(con, src_csv, dst, work):
    notes = []
    path, tmp_src = src_csv, None
    if not is_utf8(src_csv):
        path = tmp_src = reencode(src_csv, work)[0]
        notes.append("re-encoded from GB18030")
    try:
        raw = raw_header(path)
        rel = (f"read_csv('{posix(path)}', header=true, delim=',', all_varchar=true, quote='\"', escape='\"', "
               f"nullstr={NULLS}, allow_quoted_nulls=false)")
        duck = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()]
        if len(duck) != len(raw):
            raise SystemExit(f"{os.path.basename(src_csv)}: {len(raw)} header fields but {len(duck)} columns read")
        keep, numeric, rownum = [], [], None
        for k, (name_raw, name_duck) in enumerate(zip(raw, duck)):
            name = name_raw.strip()
            if not name:
                if k != 0 or rownum is not None:
                    raise SystemExit(f"{os.path.basename(src_csv)}: an unnamed column other than the first")
                rownum = name_duck
                continue
            if TIME.search(name):
                keep.append(f"TRY_CAST(NULLIF(trim({quote(name_duck)}), '') AS DOUBLE) AS {quote(name)}")
                numeric.append((name, name_duck))
            else:
                keep.append(f"NULLIF({quote(name_duck)}, '') AS {quote(name)}")
        checks = ["count(*)"]
        checks += [f"count(*) FILTER (WHERE NULLIF(trim({quote(d)}), '') IS NOT NULL AND TRY_CAST(trim({quote(d)}) AS DOUBLE) IS NULL)"
                   for _, d in numeric]
        if rownum:
            checks.append(f"count(*) FILTER (WHERE TRY_CAST({quote(rownum)} AS BIGINT) IS NULL)")
        res = con.execute(f"SELECT {', '.join(checks)} FROM {rel}").fetchone()
        n, fails = res[0], res[1:1 + len(numeric)]
        if rownum:
            if res[-1]:
                raise SystemExit(f"{os.path.basename(src_csv)}: the unnamed first column is not a row number ({res[-1]} rows)")
            notes.append("row-number column dropped")
        tmp = dst + ".tmp"
        if os.path.exists(tmp):
            open(tmp, "wb").close()
        con.execute(f"COPY (SELECT {', '.join(keep)} FROM {rel}) TO '{posix(tmp)}' (FORMAT parquet, COMPRESSION zstd)")
        os.replace(tmp, dst)
    finally:
        if tmp_src and os.path.exists(tmp_src):
            os.remove(tmp_src)
    bad = ", ".join(f"{o} {k}" for (o, _), k in zip(numeric, fails) if k)
    if bad:
        notes.append(f"values that did not cast: {bad}")
    return n, len(numeric), notes


SCI = re.compile(r"(\d)(?:\.(\d+))?[eE]\+(\d+)$")


def rounds_to(full, shown):
    from decimal import Decimal
    m = SCI.match(shown or "")
    if not m or not (full or "").isdigit():
        return False
    digits, exp = m.group(1) + (m.group(2) or ""), int(m.group(3))
    lo = Decimal(digits) * Decimal(10) ** (exp - len(digits) + 1)
    half = Decimal(5) * Decimal(10) ** (exp - len(digits))
    return lo - half <= Decimal(full) < lo + half


def link_rows(rows, cand):
    out, todo = {}, []
    for key, sn, hid, x in rows:
        c = cand.get(sn, {})
        if hid in c:
            out[key] = (hid, "exact")
            continue
        hits = [h for h in c if rounds_to(h, hid)]
        if len(hits) == 1:
            out[key] = (hits[0], "only_admission" if len(c) == 1 else "digits")
        elif hits:
            todo.append((key, sn, hits, x))
    return out, todo


def resolve_admissions(rows, cand):
    out, todo = link_rows(rows, cand)
    taken = {}
    for key, (h, _) in out.items():
        taken.setdefault(h, []).append(key)
    for h, keys in taken.items():
        if len(keys) > 1:
            for k in keys:
                out.pop(k)
    used = {h for h, _ in out.values()}
    left = {}
    for key, sn, hits, disch in todo:
        ok = [h for h in hits if h not in used and disch is not None and abs(cand[sn][h][1] - disch) <= 1]
        left[key] = set(ok)
    changed = True
    while changed:
        changed = False
        for key, ok in left.items():
            if key not in out and len(ok) == 1:
                h = next(iter(ok))
                out[key] = (h, "stay")
                used.add(h)
                for k2, ok2 in left.items():
                    if k2 != key:
                        ok2.discard(h)
                changed = True
    return out


def resolve_reports(rows, cand):
    out, todo = link_rows(rows, cand)
    for key, sn, hits, t in todo:
        ok = [h for h in hits if t is not None and cand[sn][h][0] - 1 <= t <= cand[sn][h][1] + 1]
        if len(ok) == 1:
            out[key] = (ok[0], "stay")
    return out


def write_linked(con, out, work):
    path = lambda name: posix(os.path.join(out, name + ".parquet"))
    if any(not os.path.exists(os.path.join(out, n + ".parquet")) for n in ("ptadmitable", "examreport", "medorder", "vitalsign")):
        return
    jobs = (("admissions", "ptadmitable", "Discharge_DateTime", resolve_admissions),
            ("examreport_linked", "examreport", "ExamReport_DateTime", resolve_reports))
    if all(os.path.exists(os.path.join(out, j[0] + ".parquet")) for j in jobs):
        print("  admissions, examreport_linked: already written", flush=True)
        return
    t0 = time.time()
    cand = {}
    for sn, hid, first, last in con.execute(f"""SELECT patient_SN, Hospital_ID, min(t), max(t) FROM (
            SELECT patient_SN, Hospital_ID, MedOrder_Start_DateTime AS t FROM read_parquet('{path("medorder")}')
            UNION ALL SELECT patient_SN, Hospital_ID, VitalSign_DateTime FROM read_parquet('{path("vitalsign")}'))
            GROUP BY 1, 2""").fetchall():
        cand.setdefault(sn, {})[hid] = (first if first is not None else 0.0, last if last is not None else 0.0)
    for name, src, tcol, resolve in jobs:
        dst = os.path.join(out, name + ".parquet")
        if os.path.exists(dst):
            continue
        rows = con.execute(f"""SELECT file_row_number, patient_SN, Hospital_ID, {tcol}
                               FROM read_parquet('{path(src)}', file_row_number=true)""").fetchall()
        links = resolve(rows, cand)
        fd, tmp_csv = tempfile.mkstemp(prefix="zjpph_links_", suffix=".csv", dir=work)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["rn", "Hospital_ID_linked", "admission_link"])
                for key, (h, how) in links.items():
                    w.writerow([key, h, how])
            tmp = dst + ".tmp"
            if os.path.exists(tmp):
                open(tmp, "wb").close()
            con.execute(f"""COPY (SELECT p.* EXCLUDE (file_row_number), l.Hospital_ID_linked, l.admission_link
                FROM read_parquet('{path(src)}', file_row_number=true) p
                LEFT JOIN read_csv('{posix(tmp_csv)}', header=true, all_varchar=true) l ON CAST(l.rn AS BIGINT) = p.file_row_number
                ORDER BY p.file_row_number) TO '{posix(tmp)}' (FORMAT parquet, COMPRESSION zstd)""")
            os.replace(tmp, dst)
        finally:
            os.remove(tmp_csv)
        how = {}
        for h, m in links.values():
            how[m] = how.get(m, 0) + 1
        how["not linked"] = len(rows) - len(links)
        print(f"  {name}: {len(rows)} rows from {src}; admission found: " +
              ", ".join(f"{k} {v}" for k, v in how.items()), flush=True)
    print(f"  linked copies written in {time.time() - t0:.1f} s", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="the DataTable2 folder of OMIX005817-01 with the 15 CSV files")
    ap.add_argument("--out", required=True, help="output folder; tables go to <out>/zjpph/")
    ap.add_argument("--tables", help="comma-separated table names, in any case (default: every CSV in --src)")
    ap.add_argument("--memory", default="1500MB")
    ap.add_argument("--work", default=tempfile.gettempdir(), help="folder for re-encoded temporary files (default: system temp)")
    args = ap.parse_args()
    import duckdb
    src = os.path.expanduser(args.src)
    files = sorted(glob.glob(os.path.join(src, "*.csv")))
    if not files:
        raise SystemExit(f"no CSV files in {src}")
    want = {t.strip().lower() for t in args.tables.split(",")} if args.tables else None
    out = os.path.join(os.path.expanduser(args.out), "zjpph")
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
        n, k, notes = convert(con, f, dst, args.work)
        print(f"  {table}: {n} rows, {k} time columns, {time.time() - t0:.1f} s" + (f" ({'; '.join(notes)})" if notes else ""),
              flush=True)
        done += 1
    total = len(want) if want else len(files)
    if done == total:
        write_linked(con, out, args.work)
    print("ZJPPH: all done" if done == total else f"ZJPPH: {done} of {total} tables done", flush=True)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
