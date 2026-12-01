import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DATA, CODE_DIR, RESULTS, mask, write_lines

sys.path.insert(0, os.path.join(CODE_DIR, "tools", "helpers"))
from mimic_local import connect

PARQUET = os.path.join(DATA, "mimiciv")
GU10 = {"wbc": [51301], "hb": [51222], "plt": [51265], "rdw": [51277], "cr": [50912], "bun": [51006], "glu": [50931],
        "na": [50983], "k": [50971], "hco3": [50882]}
_items = ", ".join(str(i) for v in GU10.values() for i in v)
_case = " ".join(f"WHEN l.itemid IN ({', '.join(map(str, v))}) THEN '{t}'" for t, v in GU10.items())

SQL = f"""WITH dxg AS (
  SELECT hadm_id,
    max(CASE WHEN (icd_version = 10 AND icd_code LIKE 'I63%')
              OR (icd_version = 9 AND (icd_code IN ('43301','43311','43321','43331','43381','43391','43401','43411',
                                                     '43491') OR icd_code LIKE '436%')) THEN 1 ELSE 0 END) AS ais,
    max(CASE WHEN (icd_version = 10 AND (icd_code LIKE 'I60%' OR icd_code LIKE 'I61%' OR icd_code LIKE 'I62%'
                                         OR icd_code LIKE 'G45%'))
              OR (icd_version = 9 AND (icd_code LIKE '430%' OR icd_code LIKE '431%' OR icd_code LIKE '432%'
                                       OR icd_code LIKE '435%')) THEN 1 ELSE 0 END) AS excl
  FROM hosp.diagnoses_icd GROUP BY hadm_id
),
st AS (
  SELECT i.subject_id, i.hadm_id, i.stay_id, i.intime, i.outtime, a.deathtime, p.dod,
    p.anchor_age + (extract(year FROM i.intime) - p.anchor_year) AS age,
    row_number() OVER (PARTITION BY i.subject_id ORDER BY i.intime, i.stay_id) AS rn
  FROM icu.icustays i JOIN hosp.admissions a ON a.hadm_id = i.hadm_id
  JOIN hosp.patients p ON p.subject_id = i.subject_id JOIN dxg d ON d.hadm_id = i.hadm_id
  WHERE d.ais = 1 AND d.excl = 0
),
coh AS (
  SELECT *, coalesce(deathtime, CAST(dod AS TIMESTAMP) + INTERVAL 12 HOUR) AS death_t
  FROM st WHERE rn = 1 AND age >= 18 AND outtime > intime
    AND (deathtime IS NULL OR deathtime >= intime) AND (dod IS NULL OR CAST(dod AS TIMESTAMP) + INTERVAL 1 DAY > intime)
),
lab AS (
  SELECT c.stay_id, count(DISTINCT CASE {_case} END) AS n_dom
  FROM coh c JOIN hosp.labevents l ON l.subject_id = c.subject_id
  WHERE l.itemid IN ({_items}) AND l.valuenum IS NOT NULL
    AND l.charttime >= c.intime AND l.charttime <= c.intime + INTERVAL 24 HOUR
  GROUP BY c.stay_id
),
gcs AS (
  SELECT DISTINCT c.stay_id FROM coh c JOIN icu.chartevents ce ON ce.stay_id = c.stay_id
  WHERE ce.itemid IN (220739, 223900, 223901) AND ce.valuenum IS NOT NULL
    AND ce.charttime >= c.intime AND ce.charttime <= c.intime + INTERVAL 24 HOUR
)
SELECT count(*) AS cohort,
  count(*) FILTER (WHERE death_t <= intime + INTERVAL 90 DAY) AS d90,
  count(*) FILTER (WHERE death_t <= intime + INTERVAL 24 HOUR) AS d24,
  count(*) FILTER (WHERE death_t IS NULL OR death_t > intime + INTERVAL 24 HOUR) AS alive24,
  count(*) FILTER (WHERE (death_t IS NULL OR death_t > intime + INTERVAL 24 HOUR) AND coalesce(l.n_dom, 0) >= 6) AS eval24,
  count(*) FILTER (WHERE (death_t IS NULL OR death_t > intime + INTERVAL 24 HOUR) AND coalesce(l.n_dom, 0) >= 6
                   AND g.stay_id IS NOT NULL) AS cc24,
  count(*) FILTER (WHERE (death_t IS NULL OR death_t > intime + INTERVAL 24 HOUR) AND coalesce(l.n_dom, 0) >= 6
                   AND g.stay_id IS NOT NULL AND death_t <= intime + INTERVAL 90 DAY) AS cc24_d90
FROM coh c LEFT JOIN lab l ON l.stay_id = c.stay_id LEFT JOIN gcs g ON g.stay_id = c.stay_id"""

TARGET = {"cohort": 3376, "d90": 976, "d24": 39, "alive24": 3337, "eval24": 3198, "cc24": 3186, "cc24_d90": 898}
LABELS = {"cohort": "1 cohort | first eligible ICU stay, adult AIS without exclusion codes",
          "d90": "2 events | deaths through day 90 after ICU admission", "d24": "2 events | deaths by 24 h",
          "alive24": "3 landmark | alive at 24 h", "eval24": "3 landmark | alive at 24 h with >=6 of 10 domains in 0-24 h",
          "cc24": "3 landmark | complete case (a GCS component charted in 0-24 h)",
          "cc24_d90": "4 events | post-landmark deaths through day 90, complete case"}


def main():
    con = connect(PARQUET, memory_limit="3GB", threads=4)
    try:
        rows = con.execute(SQL).fetchall()
        cols = [d[0] for d in con.description]
    finally:
        con.close()
    r = dict(zip(cols, rows[0]))
    lines = ["0 benchmark | published cohort (PMID 42756253) benchmark; ungrouped counts only; tolerance 20%"]
    ok = True
    for k, label in LABELS.items():
        m = mask(r[k])
        if not m.isdigit():
            lines.append(f"{label} | {m} (not comparable)")
            continue
        rel = (int(m) - TARGET[k]) / TARGET[k]
        ok = ok and abs(rel) <= 0.20
        lines.append(f"{label} | {m} (published {TARGET[k]}; relative difference {100 * rel:+.0f}%)")
    lines.append(f"5 tolerance | every comparable count within 20% of the published count: {ok}")
    write_lines(os.path.join(RESULTS, "benchmark.txt"), lines)


if __name__ == "__main__":
    main()
