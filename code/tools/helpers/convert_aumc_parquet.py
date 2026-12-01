import argparse
import codecs
import json
import os
import sys
import time

B, D, FLAG, V = "BIGINT", "DOUBLE", "FLAG", "VARCHAR"
TABLES = {
    "admissions": dict(patientid=B, admissionid=B, admissioncount=B, location=V, urgency=FLAG, origin=V, admittedat=B,
                       admissionyeargroup=V, dischargedat=B, lengthofstay=B, destination=V, gender=V, agegroup=V,
                       dateofdeath=B, weightgroup=V, weightsource=V, heightgroup=V, heightsource=V, specialty=V),
    "processitems": dict(admissionid=B, itemid=B, item=V, start=B, stop=B, duration=B),
    "freetextitems": dict(admissionid=B, itemid=B, item=V, value=V, comment=V, measuredat=B, registeredat=B, registeredby=V,
                          updatedat=B, updatedby=V, islabresult=FLAG),
    "procedureorderitems": dict(admissionid=B, orderid=B, ordercategoryid=B, ordercategoryname=V, itemid=B, item=V,
                                registeredat=B, registeredby=V),
    "drugitems": dict(admissionid=B, orderid=B, ordercategoryid=B, ordercategory=V, itemid=B, item=V, isadditive=FLAG,
                      isconditional=FLAG, rate=D, rateunit=V, rateunitid=B, ratetimeunitid=B, doserateperkg=FLAG, dose=D,
                      doseunit=V, doserateunit=V, doseunitid=B, doserateunitid=B, administered=D, administeredunit=V,
                      administeredunitid=B, action=V, start=B, stop=B, duration=B, solutionitemid=B, solutionitem=V,
                      solutionadministered=D, solutionadministeredunit=V, fluidin=D, iscontinuous=FLAG),
    "listitems": dict(admissionid=B, itemid=B, item=V, valueid=B, value=V, measuredat=B, registeredat=B, registeredby=V,
                      updatedat=B, updatedby=V, islabresult=FLAG),
    "numericitems": dict(admissionid=B, itemid=B, item=V, tag=V, value=D, unitid=B, unit=V, comment=V, measuredat=B,
                         registeredat=B, registeredby=V, updatedat=B, updatedby=V, islabresult=FLAG, fluidout=D),
}
FLAG_TRUE = ("1", "true", "t", "yes", "y")
FLAG_FALSE = ("0", "false", "f", "no", "n")
ENCODING = "cp1252"


def posix(path):
    return path.replace("\\", "/")


class Fallback:
    count = 0

    @staticmethod
    def handler(err):
        bad = err.object[err.start:err.end]
        Fallback.count += len(bad)
        return bad.decode("latin-1"), err.end


codecs.register_error("aumc_latin1_fallback", Fallback.handler)


def record_cut(buf):
    pos = buf.rfind(b"\n")
    while pos >= 0 and buf.count(b'"', 0, pos) % 2:
        pos = buf.rfind(b"\n", 0, pos)
    return pos


def cast_sql(types):
    sel, fails = [], []
    both = FLAG_TRUE + FLAG_FALSE
    for c, t in types.items():
        q = f'"{c}"'
        if t == FLAG:
            low = f"lower(trim({q}))"
            sel.append(f"CAST(CASE WHEN {low} IN {FLAG_TRUE} THEN 1 WHEN {low} IN {FLAG_FALSE} THEN 0 END AS SMALLINT) AS {q}")
            fails.append(f"count(*) FILTER (WHERE {q} IS NOT NULL AND trim({q}) <> '' AND {low} NOT IN {both})")
        elif t == V:
            sel.append(q)
            fails.append("0")
        else:
            sel.append(f"TRY_CAST(NULLIF(trim({q}), '') AS {t}) AS {q}")
            fails.append(f"count(*) FILTER (WHERE trim({q}) <> '' AND TRY_CAST(trim({q}) AS {t}) IS NULL)")
    return ", ".join(sel), ", ".join(fails)


def save_json(path, obj):
    with open(path + ".tmp", "w") as fh:
        json.dump(obj, fh)
    os.replace(path + ".tmp", path)


def copy_to(con, select_sql, dst):
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        open(tmp, "wb").close()
    con.execute(f"COPY ({select_sql}) TO '{posix(tmp)}' (FORMAT parquet, COMPRESSION zstd)")
    os.replace(tmp, dst)


def parse_chunk(body, cols):
    import pyarrow as pa
    import pyarrow.csv as pcsv
    before = Fallback.count
    data = body.decode(ENCODING, errors="aumc_latin1_fallback").encode("utf-8")
    tbl = pcsv.read_csv(
        pa.py_buffer(data),
        read_options=pcsv.ReadOptions(column_names=cols, block_size=32 << 20),
        parse_options=pcsv.ParseOptions(newlines_in_values=b'"' in body),
        convert_options=pcsv.ConvertOptions(column_types={c: pa.string() for c in cols}, null_values=[""],
                                            strings_can_be_null=True))
    return tbl, Fallback.count - before


def check_header(fh, table, cols):
    header = fh.readline()
    got = header.decode(ENCODING, errors="aumc_latin1_fallback").strip().split(",")
    if got != cols:
        raise SystemExit(f"{table}: the header has {len(got)} columns that differ from the {len(cols)} expected for 1.0.2: "
                         f"{', '.join(got)}")
    return len(header)


def convert_table(con, src_csv, folder, work, table, types, chunk):
    cols = list(types)
    state_path = os.path.join(work, f"{table}.state.json")
    st = dict(pos=0, part=0, rows=0, fails={}, fallback=0, done=False)
    if os.path.exists(state_path) and os.path.getsize(state_path):
        with open(state_path) as fh:
            st = json.load(fh)
    sel, fail_sql = cast_sql(types)
    size = os.path.getsize(src_csv)
    with open(src_csv, "rb") as fh:
        if st["pos"] == 0:
            st["pos"] = check_header(fh, table, cols)
        while not st["done"]:
            fh.seek(st["pos"])
            buf = fh.read(chunk)
            last = st["pos"] + len(buf) >= size
            if last:
                body = buf
            else:
                cut = record_cut(buf)
                if cut < 0:
                    raise SystemExit(f"{table}: no record ends within {chunk} bytes; give a larger --chunk-bytes")
                body = buf[:cut + 1]
            if body.strip():
                tbl, fb = parse_chunk(body, cols)
                con.register("_chunk", tbl)
                fails = con.execute(f"SELECT {fail_sql} FROM _chunk").fetchone()
                copy_to(con, f"SELECT {sel} FROM _chunk", os.path.join(folder, f"part-{st['part']:05d}.parquet"))
                con.unregister("_chunk")
                for c, k in zip(cols, fails):
                    if k:
                        st["fails"][c] = st["fails"].get(c, 0) + k
                st["fallback"] += fb
                st["part"] += 1
                st["rows"] += tbl.num_rows
            st["pos"] += len(body)
            st["done"] = last
            save_json(state_path, st)
    return st


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="folder with the seven AmsterdamUMCdb 1.0.2 CSV files")
    ap.add_argument("--out", required=True, help="folder for the copy; the tables go to <out>/aumc/<table>/")
    ap.add_argument("--tables", help="comma-separated table names (default: all seven, smallest first)")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--memory", default="8GB")
    ap.add_argument("--chunk-bytes", type=int, default=512 << 20, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    import duckdb
    from mimic_local import spill_dir
    src = os.path.expanduser(a.src)
    want = [t.strip().lower() for t in a.tables.split(",")] if a.tables else list(TABLES)
    unknown = [t for t in want if t not in TABLES]
    if unknown:
        raise SystemExit(f"unknown tables: {', '.join(unknown)} (known: {', '.join(TABLES)})")
    missing = [t for t in want if not os.path.exists(os.path.join(src, f"{t}.csv"))]
    if missing:
        raise SystemExit(f"not in {src}: {', '.join(t + '.csv' for t in missing)}")
    con = duckdb.connect()
    con.execute(f"SET threads={a.threads}; SET memory_limit='{a.memory}'; SET preserve_insertion_order=false")
    con.execute(f"SET temp_directory='{posix(spill_dir())}'")
    out = os.path.join(os.path.expanduser(a.out), "aumc")
    work = os.path.join(os.path.expanduser(a.out), "_work")
    os.makedirs(work, exist_ok=True)
    for table in want:
        folder = os.path.join(out, table)
        done_path = os.path.join(folder, "_done.txt")
        if os.path.exists(done_path) and os.path.getsize(done_path):
            print(f"  {table}: already done", flush=True)
            continue
        os.makedirs(folder, exist_ok=True)
        t1 = time.time()
        st = convert_table(con, os.path.join(src, f"{table}.csv"), folder, work, table, TABLES[table], a.chunk_bytes)
        save_json(done_path, {"rows": st["rows"], "parts": st["part"], "encoding": ENCODING, "values_not_cast": st["fails"],
                              "undefined_bytes": st["fallback"], "finished": time.strftime("%Y-%m-%d %H:%M")})
        os.remove(os.path.join(work, f"{table}.state.json"))
        fails = ", ".join(f"{c} {k}" for c, k in st["fails"].items() if k)
        note = "; ".join(x for x in (f"values that did not cast: {fails}" if fails else "",
                                     f"undefined Windows-1252 bytes {st['fallback']}" if st["fallback"] else "") if x)
        print(f"  {table}: {st['rows']} rows in {st['part']} parts, {time.time() - t1:.0f} s" + (f" ({note})" if note else ""),
              flush=True)
    print("AmsterdamUMCdb: all done", flush=True)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
