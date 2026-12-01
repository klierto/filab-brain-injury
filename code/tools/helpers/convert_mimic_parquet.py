import argparse
import glob
import gzip
import json
import os
import re
import shutil
import time

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
WORK_DIR = os.environ.get("FILAB_WORK_DIR", os.path.join(REPO_ROOT, "work"))


HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(HERE, "vendor")
MODULES = {
    "hosp": ("mimic-iv-3.1/mimic-iv-3.1/hosp", "mimic-code/mimic-iv/buildmimic/postgres/create.sql", "mimiciv_hosp",
             "mimic-code/mimic-iv/buildmimic/postgres/validate.sql"),
    "icu": ("mimic-iv-3.1/mimic-iv-3.1/icu", "mimic-code/mimic-iv/buildmimic/postgres/create.sql", "mimiciv_icu",
            "mimic-code/mimic-iv/buildmimic/postgres/validate.sql"),
    "ed": ("mimic-iv-ed-2.2/ed", "mimic-code/mimic-iv-ed/buildmimic/postgres/create.sql", "mimiciv_ed",
           "mimic-code/mimic-iv-ed/buildmimic/postgres/validate.sql"),
    "note": ("mimic-iv-note-deidentified-free-text-clinical-notes-2.2/note",
             "mimic-code/mimic-iv-note/buildmimic/postgres/create.sql", "mimiciv_note",
             "mimic-code/mimic-iv-note/buildmimic/postgres/validate.sql"),
    "ecg": ("mimic-iv-ecg-diagnostic-electrocardiogram-matched-subset-1.0", None, None, None),
    "eicu": ("eicu-collaborative-research-database-2.0", "eicu-code/build-db/duckdb/duckdb_create_tables.sql", None,
             "eicu-code/build-db/duckdb/duckdb_checks.sql"),
}
DATASETS = {"mimic": ("hosp", "icu", "ed", "note", "ecg"), "eicu": ("eicu",)}
ECG_TABLES = ("machine_measurements", "record_list", "waveform_note_links")
ECG_EXPECTED = {"machine_measurements": 800035, "waveform_note_links": 609272}
LARGE = ("icu.chartevents", "hosp.labevents", "eicu.nursecharting", "eicu.vitalperiodic")
BQ_NAMES = {"eicu.respiratorycare": {"apneaparams": "apneaparms"}}
_EICU_BOOL = {"activeupondischarge": "BOOLEAN"}
BQ_TYPES = {
    "eicu.admissiondrug": {"rxincluded": "BOOLEAN", "writtenineicu": "BOOLEAN"},
    "eicu.allergy": {"rxincluded": "BOOLEAN", "writtenineicu": "BOOLEAN"},
    "eicu.apacheapsvar": {"heartrate": "BIGINT"},
    "eicu.apachepatientresult": {"predictedicumortality": "DOUBLE", "predictedhospitalmortality": "DOUBLE",
                                 "actualventdays": "BIGINT", "unabridgedactualventdays": "BIGINT"},
    "eicu.apachepredvar": {"var03hspxlos": "BIGINT", "ejectfx": "BIGINT"},
    "eicu.careplancareprovider": _EICU_BOOL, "eicu.careplaneol": _EICU_BOOL, "eicu.careplangeneral": _EICU_BOOL,
    "eicu.careplangoal": _EICU_BOOL, "eicu.careplaninfectiousdisease": _EICU_BOOL, "eicu.diagnosis": _EICU_BOOL,
    "eicu.treatment": _EICU_BOOL,
    "eicu.customlab": {"labotherresult": "DOUBLE"},
    "eicu.infusiondrug": {"infusionrate": "DOUBLE", "drugamount": "DOUBLE", "volumeoffluid": "DOUBLE", "patientweight": "DOUBLE"},
    "eicu.intakeoutput": {"cellvaluetext": "DOUBLE"},
    "eicu.lab": {"labtypeid": "BIGINT"},
    "eicu.patient": {c: "TIME" for c in ("hospitaladmittime24", "hospitaldischargetime24", "unitadmittime24", "unitdischargetime24")},
    "eicu.respiratorycare": {"setapnearr": "BIGINT"},
    "eicu.vitalaperiodic": {c: "BIGINT" for c in ("noninvasivesystolic", "noninvasivediastolic", "noninvasivemean", "paop",
                                                  "svr", "pvr", "pvri")},
    "ecg.machine_measurements": {"cart_id": "VARCHAR"},
    "ecg.record_list": {"file_name": "VARCHAR"},
}


def read_spec(name, cols):
    over = BQ_TYPES.get(name, {})
    read = "{" + ", ".join(f"'{c}': '{'VARCHAR' if c in over else t}'" for c, t in cols) + "}"
    sel = []
    for c, t in cols:
        if c in over and t != "VARCHAR":
            inner = f"NULLIF({c}, '')"
            if t == "BIGINT":
                inner = f"CAST({inner} AS DOUBLE)"
            sel.append(f"CAST({inner} AS {t}) AS {c}")
        else:
            sel.append(c)
    return read, ", ".join(sel)


TYPES = [
    (r"(smallint|integer|int|bigint|int2|int4|int8|serial|bigserial)$", "BIGINT"),
    (r"(float|real|double precision|double|float4|float8|numeric|decimal)$", "DOUBLE"),
    (r"(varchar|character varying|char|character|text|bpchar)$", "VARCHAR"),
    (r"timestamp$", "TIMESTAMP"),
    (r"date$", "DATE"),
    (r"time$", "TIME"),
    (r"boolean$", "BOOLEAN"),
]


def parse_schema(path, schema):
    sql = open(path, encoding="utf-8").read()
    tables = {}
    pattern = r"CREATE TABLE\s+" + (re.escape(schema) + r"\." if schema else "") + r"(\w+)\s*\((.*?)\)\s*;"
    for m in re.finditer(pattern, sql, flags=re.S | re.I):
        cols = []
        for line in m.group(2).split("\n"):
            line = re.sub(r"--.*", "", line).strip().rstrip(",")
            mm = re.match(r"^([a-z_][a-z0-9_]*)\s+([a-z]+(?:\s+(?:precision|varying))?)", line, flags=re.I)
            if not mm or mm.group(1).lower() in ("constraint", "primary", "foreign", "unique", "check"):
                continue
            kind = mm.group(2).lower()
            for pat, duck in TYPES:
                if re.match(pat, kind):
                    cols.append((mm.group(1).lower(), duck))
                    break
            else:
                raise SystemExit(f"unknown column type {kind} in {schema}.{m.group(1)}")
        tables[m.group(1).lower()] = cols
    return tables


def parse_expected(path):
    sql = open(path, encoding="utf-8").read()
    return {t.lower(): int(n) for t, n in re.findall(r"SELECT\s+'(\w+)'\s+AS tbl,\s*(\d+)\s+AS row_count", sql, flags=re.I)}


def source_files(base):
    names = sorted(os.listdir(base)) if os.path.isdir(base) else []
    found = {}
    for ext in (".csv.gz", ".csv"):
        for fn in names:
            if fn.lower().endswith(ext):
                found.setdefault(fn[:-len(ext)].lower(), os.path.join(base, fn))
    return found


def catalog(src, dataset="mimic"):
    out = []
    for mod in DATASETS[dataset]:
        folder, schema_file, schema, validate = MODULES[mod]
        base = os.path.join(src, folder)
        if mod == "ecg":
            for t in ECG_TABLES:
                out.append((f"ecg.{t}", os.path.join(base, t + ".csv"), None, ECG_EXPECTED.get(t)))
            continue
        cols = parse_schema(os.path.join(VENDOR, schema_file), schema)
        expected = parse_expected(os.path.join(VENDOR, validate))
        files = source_files(base)
        for t in sorted(cols):
            rename = BQ_NAMES.get(f"{mod}.{t}", {})
            retype = BQ_TYPES.get(f"{mod}.{t}", {})
            tcols = [(rename.get(c, c), retype.get(rename.get(c, c), ty)) for c, ty in cols[t]]
            out.append((f"{mod}.{t}", files.get(t, os.path.join(base, t + ".csv.gz")), tcols, expected.get(t)))
    return out


def header_names(path):
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        return [c.strip().strip('"').lower() for c in fh.readline().rstrip("\r\n").split(",")]


def parquet_rows(con, path):
    return con.execute(f"SELECT count(*) FROM read_parquet('{path}')").fetchone()[0]


def convert(con, name, src_file, cols, expected, out_dir, tmp_dir, redo=False):
    mod, table = name.split(".")
    out = os.path.join(out_dir, mod, table + ".parquet")
    if os.path.exists(out) and not redo:
        n = parquet_rows(con, out)
        if expected is None or n == expected:
            print(f"{name} | already done | rows {n}")
            return
        print(f"{name} | existing output has rows {n}, expected {expected}: redoing")
    if not os.path.exists(src_file):
        print(f"{name} | source file missing")
        return
    if cols is not None:
        names = header_names(src_file)
        if names != [c for c, _ in cols]:
            raise SystemExit(f"{name}: CSV header does not match the schema")
        read, select = read_spec(name, cols)
        opts = f"header = true, columns = {read}"
    else:
        select = "*"
        over = BQ_TYPES.get(name, {})
        opts = "header = true, sample_size = -1" + (
            ", types = {" + ", ".join(f"'{c}': '{t}'" for c, t in over.items()) + "}" if over else "")
    tmp = os.path.join(tmp_dir, name + ".parquet")
    row_group = 20000 if mod == "note" else 1000000
    t0 = time.time()
    con.execute(f"COPY (SELECT {select} FROM read_csv('{src_file}', {opts}, delim = ',', quote = '\"', escape = '\"', "
                "allow_quoted_nulls = false)) "
                f"TO '{tmp}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {row_group})")
    n = parquet_rows(con, tmp)
    if expected is not None and n != expected:
        os.remove(tmp)
        raise SystemExit(f"{name}: rows {n}, expected {expected}; nothing copied")
    t1 = time.time()
    os.makedirs(os.path.dirname(out), exist_ok=True)
    shutil.copyfile(tmp, out + ".part")
    os.replace(out + ".part", out)
    size = os.path.getsize(tmp) / 1e6
    os.remove(tmp)
    check = "" if expected is None else " (= expected)"
    print(f"{name} | rows {n}{check} | {size:.0f} MB | convert {t1 - t0:.0f} s, copy {time.time() - t1:.0f} s")


def large_done(con, out_dir, name):
    dest = os.path.join(out_dir, *name.split("."))
    if not os.path.exists(os.path.join(dest, "_done.txt")):
        return None
    return parquet_rows(con, os.path.join(dest, "*.parquet"))


def convert_large(con, name, src_file, cols, expected, out_dir, tmp_dir, chunk_mb, redo=False):
    import indexed_gzip
    dest = os.path.join(out_dir, *name.split("."))
    done_path, redo_path = os.path.join(dest, "_done.txt"), os.path.join(dest, "_redo.txt")
    if redo and os.path.exists(done_path) and not os.path.exists(os.path.join(tmp_dir, name + ".state.json")):
        os.replace(done_path, redo_path)
        print(f"{name} | converting again (redo)")
    n_done = large_done(con, out_dir, name)
    if n_done is not None and (expected is None or n_done == expected):
        print(f"{name} | already done | rows {n_done}")
        return
    os.makedirs(dest, exist_ok=True)
    state_path = os.path.join(tmp_dir, name + ".state.json")
    idx_path = os.path.join(tmp_dir, name + ".gzidx")
    state = {"offset": None, "part": 0, "rows": 0}
    if os.path.exists(state_path):
        with open(state_path) as fh:
            state = json.load(fh)
    f = indexed_gzip.IndexedGzipFile(src_file, spacing=16 * 1024 * 1024)
    if os.path.exists(idx_path):
        f.import_index(idx_path)
    if state["offset"] is None:
        names = [c.strip().strip('"').lower() for c in f.readline().decode("utf-8").rstrip("\r\n").split(",")]
        if names != [c for c, _ in cols]:
            raise SystemExit(f"{name}: CSV header does not match the schema")
        state["offset"] = f.tell()
    f.seek(state["offset"])
    types, select = read_spec(name, cols)
    chunk = int(chunk_mb * 1024 * 1024)
    while True:
        buf = f.read(chunk)
        if not buf:
            break
        if len(buf) == chunk:
            cut = buf.rfind(b"\n")
            while cut != -1 and buf.count(b'"', 0, cut) % 2:
                cut = buf.rfind(b"\n", 0, cut)
            if cut == -1:
                raise SystemExit(f"{name}: no line break outside quotes in a piece; raise --chunk-mb")
            buf = buf[:cut + 1]
        csv_path = os.path.join(tmp_dir, name + ".piece.csv")
        part_tmp = os.path.join(tmp_dir, name + ".piece.parquet")
        with open(csv_path, "wb") as fh:
            fh.write(buf)
        con.execute(f"COPY (SELECT {select} FROM read_csv('{csv_path}', header = false, columns = {types}, delim = ',', "
                    f"quote = '\"', escape = '\"', allow_quoted_nulls = false)) TO '{part_tmp}' "
                    "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 1000000)")
        n = parquet_rows(con, part_tmp)
        out_part = os.path.join(dest, f"part-{state['part']:05d}.parquet")
        shutil.copyfile(part_tmp, out_part + ".tmp")
        os.replace(out_part + ".tmp", out_part)
        os.remove(part_tmp)
        os.remove(csv_path)
        state["offset"] += len(buf)
        state["part"] += 1
        state["rows"] += n
        f.seek(state["offset"])
        f.export_index(idx_path)
        with open(state_path, "w") as fh:
            json.dump(state, fh)
    f.close()
    total = parquet_rows(con, os.path.join(dest, "*.parquet"))
    if expected is not None and total != expected:
        raise SystemExit(f"{name}: rows {total}, expected {expected}; not marked done")
    marker = redo_path if os.path.exists(redo_path) else done_path
    with open(marker, "w") as fh:
        fh.write(f"rows {total}\n")
    if marker != done_path:
        os.replace(marker, done_path)
    for p_ in (state_path, idx_path):
        if os.path.exists(p_):
            os.remove(p_)
    check = "" if expected is None else " (= expected)"
    print(f"{name} | done | rows {total}{check} | {state['part']} part files")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=sorted(DATASETS), default="mimic",
                    help="mimic (hosp, icu, ed, note, ecg; the default) or eicu; each dataset has its own --out folder")
    ap.add_argument("--src", required=True,
                    help="folder holding mimic-iv-3.1, mimic-iv-ed-2.2, the Note, ECG and eicu-collaborative-research-database-2.0 folders")
    ap.add_argument("--out", required=True, help="Parquet folder of the dataset (module subfolders hosp, icu, ed, note, ecg; or eicu)")
    ap.add_argument("--tmp", default=os.path.join(WORK_DIR, "tmp_parquet"))
    ap.add_argument("--list", action="store_true", help="show done and missing tables, convert nothing")
    ap.add_argument("--chunk-mb", type=float, default=512, help="uncompressed megabytes per piece of a large table")
    ap.add_argument("--redo", action="store_true", help="convert the named tables again even if present (large ones too)")
    ap.add_argument("tables", nargs="*", help="module.table names, e.g. icu.chartevents (default: all)")
    a = ap.parse_args()
    src, out_dir, tmp_dir = (os.path.expanduser(p) for p in (a.src, a.out, a.tmp))
    import duckdb
    os.makedirs(tmp_dir, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET memory_limit = '2GB'; SET threads = 2; SET preserve_insertion_order = false; "
                f"SET temp_directory = '{tmp_dir}'")
    other = [m for d, mods in DATASETS.items() if d != a.dataset for m in mods if os.path.isdir(os.path.join(out_dir, m))]
    if other:
        raise SystemExit(f"--out already holds {', '.join(other)} from another dataset; give --dataset {a.dataset} its own folder")
    cat = catalog(src, a.dataset)
    if a.list:
        for name, f, cols, expected in cat:
            out = os.path.join(out_dir, *name.split(".")) + ".parquet"
            if name in LARGE:
                n = large_done(con, out_dir, name)
                parts = glob.glob(os.path.join(out_dir, *name.split("."), "part-*.parquet"))
                state = f"done, rows {n}" if n is not None else (f"{len(parts)} part files so far" if parts else "to do")
            else:
                state = f"done, rows {parquet_rows(con, out)}" if os.path.exists(out) else "to do"
            print(f"{name} | {state} | expected {expected if expected is not None else 'n/a'}")
        return
    wanted = set(a.tables)
    unknown = wanted - {c[0] for c in cat}
    if unknown:
        raise SystemExit("unknown tables: " + ", ".join(sorted(unknown)))
    for name, f, cols, expected in cat:
        if wanted and name not in wanted:
            continue
        if name in LARGE:
            convert_large(con, name, f, cols, expected, out_dir, tmp_dir, a.chunk_mb, redo=a.redo and name in wanted)
        else:
            convert(con, name, f, cols, expected, out_dir, tmp_dir, redo=a.redo and name in wanted)
    print("all requested tables done")


if __name__ == "__main__":
    main()
