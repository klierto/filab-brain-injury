dx AS (
  SELECT hadm_id,
    max(CASE WHEN seq_num <= 3 AND (icd9_code LIKE '430%' OR icd9_code LIKE '431%'
          OR icd9_code IN ('43301','43311','43321','43331','43381','43391','43401','43411','43491')
          OR icd9_code LIKE '851%' OR icd9_code LIKE '852%' OR icd9_code LIKE '853%' OR icd9_code LIKE '854%')
        THEN 1 ELSE 0 END) AS abi_core,
    max(CASE WHEN icd9_code IN ('4275', '3481') THEN 1 ELSE 0 END) AS arrest
  FROM hosp.diagnoses_icd
  GROUP BY hadm_id
),
stays AS (
  SELECT i.subject_id, i.hadm_id, i.icustay_id AS stay_id, i.intime, i.outtime, a.admittime, a.dischtime,
    a.deathtime, a.discharge_location, p.dod,
    date_diff('year', p.dob, a.admittime) AS age_years,
    row_number() OVER (PARTITION BY i.subject_id ORDER BY a.admittime, i.intime, i.icustay_id) AS rn
  FROM icu.icustays i
  JOIN hosp.admissions a ON a.hadm_id = i.hadm_id
  JOIN hosp.patients p ON p.subject_id = i.subject_id
  JOIN dx d ON d.hadm_id = i.hadm_id
  WHERE (d.abi_core = 1 OR d.arrest = 1)
),
cand AS (
  SELECT * FROM stays WHERE rn = 1 AND age_years >= 18
),
cmo AS (
  SELECT c.hadm_id, c.charttime
  FROM icu.chartevents c
  WHERE c.itemid = 128 AND c.value = 'Comfort Measures' AND c.hadm_id IN (SELECT hadm_id FROM cand)
),
cmo_before AS (
  SELECT DISTINCT s.stay_id FROM cand s JOIN cmo c ON c.hadm_id = s.hadm_id
  WHERE c.charttime <= s.intime + INTERVAL 24 HOUR
),
base AS (
  SELECT s.*, s.intime + INTERVAL 24 HOUR AS t0
  FROM cand s
  WHERE s.intime <= s.admittime + INTERVAL 24 HOUR
    AND s.outtime >= s.intime + INTERVAL 24 HOUR
    AND (s.deathtime IS NULL OR s.deathtime > s.intime + INTERVAL 24 HOUR)
    AND (s.dod IS NULL OR CAST(s.dod AS TIMESTAMP) + INTERVAL 12 HOUR > s.intime + INTERVAL 24 HOUR)
    AND s.stay_id NOT IN (SELECT stay_id FROM cmo_before)
),
lab AS (
  SELECT b.stay_id,
    CASE WHEN l.itemid = 51222 THEN 'hb' WHEN l.itemid = 51301 THEN 'wbc' WHEN l.itemid = 51265 THEN 'plt'
         WHEN l.itemid = 51277 THEN 'rdw' WHEN l.itemid = 51250 THEN 'mcv' WHEN l.itemid IN (51244, 51133) THEN 'lymph'
         WHEN l.itemid = 51256 THEN 'neut' WHEN l.itemid = 50983 THEN 'na' WHEN l.itemid = 50971 THEN 'k'
         WHEN l.itemid = 50902 THEN 'cl' WHEN l.itemid = 50882 THEN 'hco3' WHEN l.itemid = 51006 THEN 'bun'
         WHEN l.itemid = 50912 THEN 'cr' WHEN l.itemid = 50931 THEN 'glu' WHEN l.itemid = 50893 THEN 'ca'
         WHEN l.itemid = 50960 THEN 'mg' WHEN l.itemid = 50970 THEN 'phos' WHEN l.itemid = 50862 THEN 'alb'
         WHEN l.itemid = 50885 THEN 'tbil' WHEN l.itemid = 50861 THEN 'alt' WHEN l.itemid = 50878 THEN 'ast'
         WHEN l.itemid = 50863 THEN 'alp' WHEN l.itemid = 51237 THEN 'inr' WHEN l.itemid = 51275 THEN 'ptt'
         WHEN l.itemid = 50889 THEN 'crp' END AS test
  FROM base b
  JOIN hosp.labevents l ON l.subject_id = b.subject_id
  WHERE l.itemid IN (51222, 51301, 51265, 51277, 51250, 51244, 51133, 51256, 50983, 50971, 50902, 50882, 51006,
                     50912, 50931, 50893, 50960, 50970, 50862, 50885, 50861, 50878, 50863, 51237, 51275, 50889)
    AND l.valuenum IS NOT NULL
    AND l.charttime >= b.intime AND l.charttime <= b.intime + INTERVAL 24 HOUR
),
labn AS (
  SELECT stay_id, count(DISTINCT CASE WHEN test IN ('hb', 'wbc', 'plt', 'rdw', 'mcv', 'na', 'k', 'cl', 'hco3', 'bun', 'cr', 'glu', 'ca', 'mg', 'phos', 'tbil', 'alt', 'ast', 'alp', 'inr', 'ptt') THEN test END) AS n_tests FROM lab GROUP BY stay_id
),
elig AS (
  SELECT stay_id AS subject_id, 'CareVue 2001-2008' AS era FROM base
),
expo AS (
  SELECT b.stay_id AS subject_id, b.t0, CAST(NULL AS VARCHAR) AS arm
  FROM base b JOIN labn n ON n.stay_id = b.stay_id
  WHERE n.n_tests >= 15
),
ev AS (
  SELECT x.subject_id, x.t0,
    CASE WHEN s.deathtime IS NOT NULL AND s.deathtime <= s.dischtime + INTERVAL 1 DAY THEN s.deathtime END AS death_ih_t,
    coalesce(s.deathtime, CAST(s.dod AS TIMESTAMP) + INTERVAL 12 HOUR) AS death_any_t,
    least(
      (SELECT min(c.charttime) FROM cmo c WHERE c.hadm_id = s.hadm_id AND c.charttime > x.t0),
      CASE WHEN s.discharge_location IN ('HOSPICE-HOME', 'HOSPICE-MEDICAL FACILITY') THEN s.dischtime END
    ) AS wlst_t
  FROM expo x JOIN base s ON s.stay_id = x.subject_id
),
outc AS (
  SELECT subject_id, 'death_or_wlst_ih_30d' AS outcome,
    date_diff('minute', t0, least(death_ih_t, wlst_t)) / 60.0 AS event_h
  FROM ev
  WHERE least(death_ih_t, wlst_t) <= t0 + INTERVAL 30 DAY
  UNION ALL
  SELECT subject_id, 'death_ih_no_wlst_30d', date_diff('minute', t0, death_ih_t) / 60.0
  FROM ev
  WHERE death_ih_t IS NOT NULL AND death_ih_t <= t0 + INTERVAL 30 DAY AND (wlst_t IS NULL OR wlst_t > death_ih_t)
  UNION ALL
  SELECT subject_id, 'wlst_30d', date_diff('minute', t0, wlst_t) / 60.0
  FROM ev
  WHERE wlst_t IS NOT NULL AND wlst_t <= t0 + INTERVAL 30 DAY AND (death_ih_t IS NULL OR death_ih_t >= wlst_t)
  UNION ALL
  SELECT subject_id, 'death_or_wlst_any_30d', date_diff('minute', t0, least(death_any_t, wlst_t)) / 60.0
  FROM ev
  WHERE least(death_any_t, wlst_t) <= t0 + INTERVAL 30 DAY
),
gcs AS (
  SELECT DISTINCT b.stay_id
  FROM base b JOIN icu.chartevents ce ON ce.icustay_id = b.stay_id
  WHERE ce.itemid = 454 AND ce.value IS NOT NULL
    AND ce.charttime >= b.intime AND ce.charttime <= b.intime + INTERVAL 24 HOUR
),
tests AS (
  SELECT * FROM (VALUES ('hb'), ('wbc'), ('plt'), ('rdw'), ('mcv'), ('na'), ('k'), ('cl'), ('hco3'), ('bun'),
    ('cr'), ('glu'), ('ca'), ('mg'), ('phos'), ('tbil'), ('alt'), ('ast'), ('alp'), ('inr'), ('ptt')) AS t(test)
),
labset AS (
  SELECT DISTINCT stay_id, test FROM lab
),
conf AS (
  SELECT x.subject_id, 'gcs_motor_24h' AS item, g.stay_id IS NOT NULL AS available
  FROM expo x LEFT JOIN gcs g ON g.stay_id = x.subject_id
  UNION ALL
  SELECT x.subject_id, 'test_' || t.test, s.stay_id IS NOT NULL
  FROM expo x CROSS JOIN tests t
  LEFT JOIN labset s ON s.stay_id = x.subject_id AND s.test = t.test
)
