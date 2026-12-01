import argparse
import glob
import json
import os
import sys
import time

SMALL = ("cases", "d_references", "data_range", "data_ref", "unitlog")
B, D = "BIGINT", "DOUBLE"
TYPED = {
    "laboratory": dict(id=B, CaseID=B, LaboratoryID=B, Offset=B, LaboratoryValue=D, LaboratoryType=B),
    "medication": dict(id=B, CaseID=B, PatientID=B, DrugID=B, Offset=B, OffsetDrugEnd=B, IsSingleDose=B, Amount=D,
                       AmountPerMinute=D, GivenState=B),
}
FLOAT_H = dict(id=B, CaseID=B, DataID=B, Offset=B, Val=D, cnt=B)


def posix(path):
    return path.replace("\\", "/")


def discard(path):
    if not os.path.exists(path):
        return
    try:
        os.remove(path)
    except PermissionError:
        open(path, "wb").close()


def copy_to(con, select_sql, dst, extra=""):
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        open(tmp, "wb").close()
    con.execute(f"COPY ({select_sql}) TO '{posix(tmp)}' (FORMAT parquet{extra})")
    os.replace(tmp, dst)


def small_table(con, src, out, table):
    dst = os.path.join(out, f"{table}.parquet")
    if os.path.exists(dst):
        return
    copy_to(con, f"""SELECT * FROM read_csv('{posix(os.path.join(src, table + '.csv.gz'))}', header=true, sample_size=-1,
                    quote='"', escape='"')""", dst)
    n = con.execute(f"SELECT count(*) FROM read_parquet('{posix(dst)}')").fetchone()[0]
    print(f"  {table}: {n} rows", flush=True)


def cast_sql(types, extra_cols=()):
    sel = ", ".join([f'TRY_CAST(NULLIF("{c}", \'\') AS {t}) AS "{c}"' for c, t in types.items()] + [f'"{c}"' for c in extra_cols])
    fails = ", ".join(f'count(*) FILTER (WHERE NULLIF("{c}", \'\') IS NOT NULL AND TRY_CAST("{c}" AS {t}) IS NULL)'
                      for c, t in types.items())
    return sel, fails


def typed_table(con, src, table, types, dst, extra_cols=()):
    if os.path.exists(dst):
        return None
    cols = ", ".join(f'"{c}"' for c in list(types) + list(extra_cols))
    con.execute(f"""CREATE OR REPLACE TEMP TABLE _t AS SELECT {cols} FROM read_csv('{posix(os.path.join(src, table + '.csv.gz'))}',
                    header=true, all_varchar=true, quote='"', escape='"')""")
    sel, fail_sql = cast_sql(types, extra_cols)
    fails = con.execute(f"SELECT {fail_sql} FROM _t").fetchall()[0]
    copy_to(con, f"SELECT {sel} FROM _t", dst)
    n = con.execute("SELECT count(*) FROM _t").fetchall()[0][0]
    con.execute("DROP TABLE _t")
    bad = ", ".join(f"{c} {k}" for c, k in zip(types, fails) if k)
    return n, bad


class GzCsvStream:

    def __init__(self, path, work, name):
        self.path = path
        self.state_path = os.path.join(work, f"{name}.state.json")
        self.index_path = os.path.join(work, f"{name}.idx")
        self.st = {"pos": 0, "cols": None, "part": 0, "rows": 0, "fails": {}, "done": False}
        if os.path.exists(self.state_path) and os.path.getsize(self.state_path):
            self.st = json.load(open(self.state_path))

    def save(self, f):
        if not self.st["done"]:
            f.export_index(self.index_path + ".tmp")
            os.replace(self.index_path + ".tmp", self.index_path)
        json.dump(self.st, open(self.state_path + ".tmp", "w"))
        os.replace(self.state_path + ".tmp", self.state_path)

    def cleanup(self):
        for p in (self.index_path, self.index_path + ".tmp", self.state_path, self.state_path + ".tmp"):
            discard(p)

    def run(self, on_chunk, chunk=128 << 20):
        import csv
        import indexed_gzip as igz
        st = self.st
        f = igz.IndexedGzipFile(self.path, spacing=64 << 20, readbuf_size=16 << 20)
        if os.path.exists(self.index_path) and os.path.getsize(self.index_path):
            f.import_index(self.index_path)
        if st["cols"] is None:
            head = f.read(1 << 16)
            nl = head.find(b"\n")
            st["cols"] = next(csv.reader([head[:nl].decode("utf-8-sig").rstrip("\r")]))
            st["pos"] = nl + 1
        while not st["done"]:
            f.seek(st["pos"])
            buf = f.read(chunk)
            if len(buf) < chunk:
                body = buf
                st["done"] = True
            else:
                cut = buf.rfind(b"\n")
                if cut < 0:
                    raise RuntimeError("line longer than the read chunk")
                body = buf[:cut + 1]
            if body.strip():
                on_chunk(body, st)
            st["pos"] += len(body)
            self.save(f)
        f.close()
        return st


def float_h_streamed(con, src, folder, work, rawdata, chunk):
    import pyarrow as pa
    import pyarrow.csv as pcsv
    types = dict(FLOAT_H)
    keep = list(types) + (["rawdata"] if rawdata else [])
    sel, fail_sql = cast_sql(types, ("rawdata",) if rawdata else ())

    def on_chunk(body, st):
        ro = pcsv.ReadOptions(column_names=st["cols"], block_size=16 << 20)
        po = pcsv.ParseOptions(newlines_in_values=False)
        co = pcsv.ConvertOptions(include_columns=keep, column_types={c: pa.string() for c in keep},
                                 null_values=[""], strings_can_be_null=True)
        chunk_tbl = pcsv.read_csv(pa.py_buffer(body), read_options=ro, parse_options=po, convert_options=co)
        con.register("_chunk", chunk_tbl)
        fails = con.execute(f"SELECT {fail_sql} FROM _chunk").fetchall()[0]
        copy_to(con, f"SELECT {sel} FROM _chunk", os.path.join(folder, f"part-{st['part']:05d}.parquet"), ", COMPRESSION zstd")
        con.unregister("_chunk")
        for c, k in zip(types, fails):
            st["fails"][c] = st["fails"].get(c, 0) + k
        st["part"] += 1
        st["rows"] += chunk_tbl.num_rows

    s = GzCsvStream(os.path.join(src, "data_float_h.csv.gz"), work, "data_float_h")
    st = s.run(on_chunk, chunk)
    return s, st


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="folder with the SICdb csv.gz files")
    ap.add_argument("--out", required=True, help="folder for the copy; the tables go to <out>/sicdb")
    ap.add_argument("--rawdata", action="store_true", help="keep data_float_h.rawdata (per-minute values, large)")
    ap.add_argument("--whole", action="store_true", help="convert data_float_h in one go with DuckDB, as without indexed_gzip")
    ap.add_argument("--chunk-bytes", type=int, default=128 << 20, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    import duckdb
    t0 = time.time()
    src = os.path.expanduser(a.src)
    out = os.path.join(os.path.expanduser(a.out), "sicdb")
    work = os.path.join(os.path.expanduser(a.out), "_work")
    os.makedirs(out, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=2; SET memory_limit='2GB'; SET preserve_insertion_order=false")
    tmp = os.path.join(work, "duck_tmp")
    os.makedirs(tmp, exist_ok=True)
    con.execute(f"SET temp_directory='{posix(tmp)}'")
    for table in SMALL:
        small_table(con, src, out, table)
    for table, types in TYPED.items():
        res = typed_table(con, src, table, types, os.path.join(out, f"{table}.parquet"))
        if res:
            print(f"  {table}: {res[0]} rows" + (f"; values that did not cast: {res[1]}" if res[1] else ""), flush=True)
    folder = os.path.join(out, "data_float_h")
    os.makedirs(folder, exist_ok=True)
    done_path = os.path.join(folder, "_done.txt")
    if os.path.exists(done_path) and os.path.getsize(done_path):
        print("  data_float_h: already done", flush=True)
        print(f"SICdb: all done ({time.time() - t0:.0f} s)", flush=True)
        return 0
    try:
        import indexed_gzip
        import pyarrow
        streamed = not a.whole
    except ImportError:
        streamed = False
    state = os.path.join(work, "data_float_h.state.json")
    stream_parts = glob.glob(os.path.join(folder, "part-0*.parquet"))
    whole_part = os.path.join(folder, "part-whole.parquet")
    if not streamed and ((os.path.exists(state) and os.path.getsize(state)) or stream_parts):
        sys.exit(f"data_float_h: a streamed read is part-way ({len(stream_parts)} parts). Finish it as a stream (indexed_gzip "
                 f"and pyarrow, without --whole), or remove {folder} and {work} to start again with --whole")
    if streamed and os.path.exists(whole_part):
        sys.exit(f"data_float_h: {whole_part} comes from a --whole run; run with --whole again, or remove {folder} to stream")
    if streamed:
        s, st = float_h_streamed(con, src, folder, work, a.rawdata, a.chunk_bytes)
        rows, bad = st["rows"], ", ".join(f"{c} {k}" for c, k in st["fails"].items() if k)
    else:
        rows, bad = typed_table(con, src, "data_float_h", dict(FLOAT_H), whole_part, ("rawdata",) if a.rawdata else ())
        s = None
    with open(done_path + ".tmp", "w") as fh:
        fh.write(json.dumps({"rows": rows, "rawdata": a.rawdata, "streamed": streamed, "finished": time.strftime("%Y-%m-%d %H:%M")}))
    os.replace(done_path + ".tmp", done_path)
    if s is not None:
        s.cleanup()
    print(f"  data_float_h: done, {rows} rows" + (f"; values that did not cast: {bad}" if bad else ""), flush=True)
    print(f"SICdb: all done ({time.time() - t0:.0f} s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
