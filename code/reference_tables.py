import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "helpers"))
from masking import mask
from mimic_local import connect

DATA = os.environ.get("FILAB_DATA_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"))
OUT = os.environ.get("FILAB_RESULTS_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "results"))
os.makedirs(OUT, exist_ok=True)

MIMIC = {
    "hb": [51222], "wbc": [51301], "plt": [51265], "rdw": [51277], "mcv": [51250], "na": [50983], "k": [50971],
    "cl": [50902], "hco3": [50882], "bun": [51006], "cr": [50912], "glu": [50931], "ca": [50893], "mg": [50960],
    "phos": [50970], "tbil": [50885], "alt": [50861], "ast": [50878], "alp": [50863], "inr": [51237], "ptt": [51275],
}


def floor5(k, n):
    if not n:
        return "NA"
    return str(5 * math.floor(100.0 * k / n / 5))


def table_a():
    con = connect(os.path.join(DATA, "mimiciv"), memory_limit="3GB", threads=4)
    lines = ["test\titemids\tsex\tlower\tupper\tshare_of_rows_with_this_pair_pct\tunit"]
    try:
        for test, items in MIMIC.items():
            ids = ", ".join(map(str, items))
            for sex in ("all", "F", "M"):
                sexf = "" if sex == "all" else f"AND p.gender = '{sex}'"
                r = con.execute(f"""
                    WITH x AS (
                      SELECT l.ref_range_lower AS lo, l.ref_range_upper AS hi, l.valueuom AS u
                      FROM hosp.labevents l JOIN hosp.patients p ON p.subject_id = l.subject_id
                      WHERE l.itemid IN ({ids}) AND l.ref_range_lower IS NOT NULL AND l.ref_range_upper IS NOT NULL {sexf})
                    SELECT lo, hi, count(*) AS n, (SELECT count(*) FROM x) AS tot,
                           (SELECT mode(u) FROM x) AS unit
                    FROM x GROUP BY lo, hi ORDER BY n DESC LIMIT 1""").fetchone()
                if r is None:
                    lines.append(f"{test}\t{ids}\t{sex}\tNA\tNA\tNA\tNA")
                    continue
                lo, hi, n, tot, unit = r
                lines.append(f"{test}\t{ids}\t{sex}\t{lo}\t{hi}\t{floor5(n, tot)}\t{unit}")
    finally:
        con.close()
    with open(os.path.join(OUT, "reference_table_mimiciv.tsv"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


UNIT_Q = {
    "mimiciv": (os.path.join(DATA, "mimiciv"),
                "SELECT itemid::VARCHAR, valueuom, count(*) FROM hosp.labevents WHERE itemid IN ({ids}) GROUP BY 1, 2",
                [i for v in MIMIC.values() for i in v]),
    "nwicu": (os.path.join(DATA, "nwicu"),
              "SELECT itemid::VARCHAR, valueuom, count(*) FROM hosp.labevents WHERE itemid IN ({ids}) GROUP BY 1, 2",
              [100007, 100016, 100014, 100008, 100017, 100010, 100011, 100012, 100013, 100004, 100002, 100001, 100003,
               100009, 100015, 100020, 100042, 100032, 100033, 100030, 100046, 100034]),
    "eicu": (os.path.join(DATA, "eicu"),
             "SELECT labname, labmeasurenamesystem, count(*) FROM eicu.lab WHERE labname IN ({ids}) GROUP BY 1, 2",
             ["'Hgb'", "'WBC x 1000'", "'platelets x 1000'", "'RDW'", "'MCV'", "'sodium'", "'potassium'", "'chloride'",
              "'bicarbonate'", "'BUN'", "'creatinine'", "'glucose'", "'calcium'", "'magnesium'", "'phosphate'",
              "'total bilirubin'", "'ALT (SGPT)'", "'AST (SGOT)'", "'alkaline phos.'", "'PT - INR'", "'PTT'"]),
    "aumc": (os.path.join(DATA, "aumc"),
             "SELECT itemid::VARCHAR || ' ' || item, unit, count(*) FROM aumc.numericitems WHERE itemid IN ({ids}) GROUP BY 1, 2",
             [6778, 9960, 6779, 9965, 6797, 9964, 10409, 18952, 9968, 6840, 9924, 6835, 9927, 6819, 9930, 6810, 9992,
              6850, 9943, 6836, 9941, 14216, 6833, 9947, 6817, 9933, 6839, 9952, 6828, 9935, 6813, 9945, 6800, 11978,
              6806, 11990, 6803, 11984, 6789, 11893, 11894, 7821, 11944, 17982]),
    "sicdb": (os.path.join(DATA, "sicdb"),
              "SELECT ReferenceGlobalID::VARCHAR || ' ' || ReferenceValue, coalesce(ReferenceUnit, ''), 0 FROM sicdb.d_references "
              "WHERE ReferenceName = 'Laboratory' AND ReferenceGlobalID IN ({ids})",
              [289, 301, 314, 315, 3119, 286, 469, 463, 685, 450, 683, 456, 451, 666, 355, 367, 368, 348, 656, 457, 468,
               471, 333, 617, 616, 609, 3128, 243, 597]),
    "zjpph": (os.path.join(DATA, "zjpph"),
              "SELECT Lab_itemName_Eng, Unit_measure, count(*) FROM zjpph.lab WHERE Lab_itemName_Eng IN ({ids}) GROUP BY 1, 2",
              ["'hemoglobin'", "'White blood cell count'", "'platelet count'", "'Red blood cell distribution width'",
               "'Average red blood cell volume'", "'carbon dioxide'", "'Total carbon dioxide'", "'Actual bicarbonate'",
               "'urea'", "'creatinine'", "'glucose'", "'calcium'", "'phosphorus'", "'total bilirubin'",
               "'Alanine aminotransferase'", "'Aspartate aminotransferase'", "'alkaline phosphatase'",
               "'International standardization ratio'", "'Partial thromboplastin time'"]),
}


def table_b():
    lines = ["0 check | unit strings per mapped laboratory item (metadata; row counts masked; SICdb: dictionary unit)"]
    for db, (path, q, ids) in UNIT_Q.items():
        con = connect(path, memory_limit="2GB", threads=4)
        try:
            rows = con.execute(q.format(ids=", ".join(map(str, ids)))).fetchall()
            for item, unit, n in sorted(rows, key=lambda r: (str(r[0]), -r[2])):
                lines.append(f"{db} | {item} | {unit} | rows {mask(n) if n else 'dictionary'}")
        finally:
            con.close()
    with open(os.path.join(OUT, "units_by_database.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    {"a": table_a, "b": table_b}[sys.argv[1]]()
