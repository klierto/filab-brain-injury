import argparse
import os
import re
import shutil
import sys
import time

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
WORK_DIR = os.environ.get("FILAB_WORK_DIR", os.path.join(REPO_ROOT, "work"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mimic_local import connect


CONCEPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor", "mimic-code", "mimic-iv", "concepts_duckdb")
PARTS = {
    "suspicion_of_infection": (8, [
        ("  FROM mimiciv_derived.antibiotic AS abx\n",
         "  FROM (SELECT * FROM mimiciv_derived.antibiotic WHERE subject_id % {n} = {k}) AS abx\n"),
        ("  FROM mimiciv_hosp.microbiologyevents\n",
         "  FROM (SELECT * FROM mimiciv_hosp.microbiologyevents WHERE subject_id % {n} = {k}) AS microbiologyevents\n"),
    ]),
}


def scripts():
    text = open(os.path.join(CONCEPTS, "duckdb.sql"), encoding="utf-8").read()
    out = []
    for rel in re.findall(r"^\.read\s+(\S+\.sql)\s*$", text, flags=re.M):
        sql = open(os.path.join(CONCEPTS, rel), encoding="utf-8").read()
        m = re.search(r"CREATE TABLE\s+mimiciv_derived\.(\w+)", sql, flags=re.I)
        if not m:
            raise SystemExit(f"{rel}: no CREATE TABLE mimiciv_derived.<name>")
        out.append((rel, m.group(1).lower()))
    return out


def run_parts(con, name, sql, n, subs):
    con.execute("CREATE TABLE IF NOT EXISTS build_parts (name VARCHAR, k INTEGER)")
    done = {r[0] for r in con.execute("SELECT k FROM build_parts WHERE name = ?", [name]).fetchall()}
    if not done:
        con.execute(f"DROP TABLE IF EXISTS mimiciv_derived.{name}")
    head = f"DROP TABLE IF EXISTS mimiciv_derived.{name}; CREATE TABLE mimiciv_derived.{name} AS"
    if sql.count(head) != 1:
        raise SystemExit(f"{name}: unexpected script head")
    for k in range(n):
        if k in done:
            continue
        part = sql
        for old, new in subs:
            if part.count(old) != 1:
                raise SystemExit(f"{name}: pattern not found exactly once: {old.strip()}")
            part = part.replace(old, new.format(n=n, k=k))
        exists = con.execute("SELECT count(*) FROM duckdb_tables() WHERE schema_name = 'mimiciv_derived' AND table_name = ?",
                             [name]).fetchone()[0]
        part = part.replace(head, f"INSERT INTO mimiciv_derived.{name}" if exists else f"CREATE TABLE mimiciv_derived.{name} AS")
        t0 = time.time()
        con.execute("BEGIN TRANSACTION")
        con.execute(part)
        con.execute("INSERT INTO build_parts VALUES (?, ?)", [name, k])
        con.execute("COMMIT")
        done.add(k)
        print(f"{name} | part {len(done)}/{n} | {time.time() - t0:.0f} s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet-dir", required=True)
    ap.add_argument("--build-db", default=os.path.join(WORK_DIR, "derived_build.duckdb"))
    ap.add_argument("--tmp", default=os.path.join(WORK_DIR, "tmp_parquet"))
    ap.add_argument("--memory-limit", default="2.5GB")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    pq = os.path.expanduser(a.parquet_dir)
    out_dir = os.path.join(pq, "derived")
    tmp_dir = os.path.expanduser(a.tmp)
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(tmp_dir, exist_ok=True)
    todo = scripts()
    if a.list:
        for rel, name in todo:
            done = os.path.exists(os.path.join(out_dir, name + ".parquet"))
            print(f"{name} | {'done' if done else 'to do'} | {rel}")
        return
    con = connect(pq, memory_limit=a.memory_limit, database=os.path.expanduser(a.build_db))
    con.execute("CREATE SCHEMA IF NOT EXISTS mimiciv_derived")
    for rel, name in todo:
        out = os.path.join(out_dir, name + ".parquet")
        if os.path.exists(out):
            continue
        t0 = time.time()
        kind = con.execute("SELECT 'view' FROM duckdb_views() WHERE schema_name = 'mimiciv_derived' AND view_name = ? "
                           "UNION ALL SELECT 'table' FROM duckdb_tables() WHERE schema_name = 'mimiciv_derived' AND table_name = ?",
                           [name, name]).fetchall()
        if ("view",) in kind:
            con.execute(f"DROP VIEW mimiciv_derived.{name}")
        sql = open(os.path.join(CONCEPTS, rel), encoding="utf-8").read()
        if name in PARTS:
            n_parts, subs = PARTS[name]
            run_parts(con, name, sql, n_parts, subs)
        else:
            con.execute(sql)
        tmp = os.path.join(tmp_dir, f"derived.{name}.parquet")
        con.execute(f"COPY mimiciv_derived.{name} TO '{tmp}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 1000000)")
        n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp}')").fetchone()[0]
        t1 = time.time()
        shutil.copyfile(tmp, out + ".part")
        os.replace(out + ".part", out)
        os.remove(tmp)
        con.execute(f"DROP TABLE mimiciv_derived.{name}")
        con.execute(f"CREATE VIEW mimiciv_derived.{name} AS SELECT * FROM read_parquet('{out}')")
        if name in PARTS:
            con.execute("DELETE FROM build_parts WHERE name = ?", [name])
        con.execute("CHECKPOINT")
        print(f"{name} | rows {n} | build {t1 - t0:.0f} s, copy {time.time() - t1:.0f} s")
    print("all concepts done")


if __name__ == "__main__":
    main()
