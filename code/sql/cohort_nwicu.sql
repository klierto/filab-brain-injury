dx AS (
  SELECT hadm_id,
    max(CASE WHEN seq_num <= 3 AND (
          (icd_version = 10 AND (icd_code LIKE 'I60%' OR icd_code LIKE 'I61%' OR icd_code LIKE 'I63%'
                                 OR (icd_code LIKE 'S06%' AND icd_code NOT LIKE 'S060%')))
       OR (icd_version = 9 AND (icd_code LIKE '430%' OR icd_code LIKE '431%'
                                OR icd_code IN ('43301','43311','43321','43331','43381','43391','43401','43411','43491')
                                OR icd_code LIKE '851%' OR icd_code LIKE '852%' OR icd_code LIKE '853%' OR icd_code LIKE '854%')))
        THEN 1 ELSE 0 END) AS abi_core,
    max(CASE WHEN (icd_version = 10 AND (icd_code LIKE 'I46%' OR icd_code = 'G931'))
               OR (icd_version = 9 AND icd_code IN ('4275', '3481')) THEN 1 ELSE 0 END) AS arrest
  FROM hosp.diagnoses_icd
  GROUP BY hadm_id
),
stays AS (
  SELECT i.subject_id, i.hadm_id, i.stay_id, i.intime, i.outtime, a.admittime, a.dischtime,
    CASE WHEN a.deathtime >= a.admittime AND a.deathtime <= a.dischtime + INTERVAL 1 DAY THEN a.deathtime END AS deathtime,
    a.discharge_location, p.anchor_year_group,
    row_number() OVER (PARTITION BY i.subject_id ORDER BY a.admittime, i.intime, i.stay_id) AS rn
  FROM icu.icustays i
  JOIN hosp.admissions a ON a.hadm_id = i.hadm_id
  JOIN hosp.patients p ON p.subject_id = i.subject_id
  JOIN dx d ON d.hadm_id = i.hadm_id
  WHERE (d.abi_core = 1 OR d.arrest = 1) AND p.anchor_age >= 18
),
cand AS (
  SELECT * FROM stays WHERE rn = 1
),
hospice AS (
  SELECT pe.hadm_id, pe.starttime AS charttime
  FROM icu.procedureevents pe
  WHERE pe.itemid = 795187 AND pe.hadm_id IN (SELECT hadm_id FROM cand)
),
hospice_before AS (
  SELECT DISTINCT s.stay_id FROM cand s JOIN hospice h ON h.hadm_id = s.hadm_id
  WHERE h.charttime <= s.intime + INTERVAL 24 HOUR
),
base AS (
  SELECT s.*, s.intime + INTERVAL 24 HOUR AS t0
  FROM cand s
  WHERE s.intime <= s.admittime + INTERVAL 24 HOUR
    AND s.outtime >= s.intime + INTERVAL 24 HOUR
    AND (s.deathtime IS NULL OR s.deathtime > s.intime + INTERVAL 24 HOUR)
    AND s.stay_id NOT IN (SELECT stay_id FROM hospice_before)
),
lab AS (
  SELECT b.stay_id,
    CASE WHEN l.itemid = 100007 THEN 'hb' WHEN l.itemid = 100016 THEN 'wbc' WHEN l.itemid = 100014 THEN 'plt'
         WHEN l.itemid = 100008 THEN 'rdw' WHEN l.itemid = 100017 THEN 'mcv' WHEN l.itemid IN (100023, 100037) THEN 'lymph'
         WHEN l.itemid IN (100022, 100038) THEN 'neut' WHEN l.itemid = 100010 THEN 'na' WHEN l.itemid = 100011 THEN 'k'
         WHEN l.itemid = 100012 THEN 'cl' WHEN l.itemid = 100013 THEN 'hco3' WHEN l.itemid = 100004 THEN 'bun'
         WHEN l.itemid = 100002 THEN 'cr' WHEN l.itemid = 100001 THEN 'glu' WHEN l.itemid = 100003 THEN 'ca'
         WHEN l.itemid = 100009 THEN 'mg' WHEN l.itemid = 100015 THEN 'phos' WHEN l.itemid = 100021 THEN 'alb'
         WHEN l.itemid = 100020 THEN 'tbil' WHEN l.itemid = 100042 THEN 'alt' WHEN l.itemid = 100032 THEN 'ast'
         WHEN l.itemid = 100033 THEN 'alp' WHEN l.itemid = 100030 THEN 'inr' WHEN l.itemid = 100046 THEN 'ptt'
         WHEN l.itemid IN (100053, 100251) THEN 'crp' END AS test
  FROM base b
  JOIN hosp.labevents l ON l.subject_id = b.subject_id
  WHERE l.itemid IN (100007, 100016, 100014, 100008, 100017, 100023, 100037, 100022, 100038, 100010, 100011, 100012,
                     100013, 100004, 100002, 100001, 100003, 100009, 100015, 100021, 100020, 100042, 100032, 100033,
                     100030, 100046, 100053, 100251)
    AND l.valuenum IS NOT NULL
    AND l.charttime >= b.intime AND l.charttime <= b.intime + INTERVAL 24 HOUR
),
labn AS (
  SELECT stay_id, count(DISTINCT CASE WHEN test IN ('hb', 'wbc', 'plt', 'rdw', 'mcv', 'na', 'k', 'cl', 'hco3', 'bun', 'cr', 'glu', 'ca', 'mg', 'phos', 'tbil', 'alt', 'ast', 'alp', 'inr', 'ptt') THEN test END) AS n_tests FROM lab GROUP BY stay_id
),
elig AS (
  SELECT stay_id AS subject_id, anchor_year_group AS era FROM base
),
expo AS (
  SELECT b.stay_id AS subject_id, b.t0, CAST(NULL AS VARCHAR) AS arm
  FROM base b JOIN labn n ON n.stay_id = b.stay_id
  WHERE n.n_tests >= 15
),
ev AS (
  SELECT x.subject_id, x.t0, s.deathtime AS death_t,
    least(
      (SELECT min(h.charttime) FROM hospice h WHERE h.hadm_id = s.hadm_id AND h.charttime > x.t0),
      CASE WHEN s.discharge_location IN ('HOME WITH HOSPICE', 'INPATIENT HOSPICE', 'EXPIRED - HOSPICE') THEN s.dischtime END
    ) AS wlst_t
  FROM expo x JOIN base s ON s.stay_id = x.subject_id
),
outc AS (
  SELECT subject_id, 'death_no_wlst_30d' AS outcome, date_diff('minute', t0, death_t) / 60.0 AS event_h
  FROM ev
  WHERE death_t IS NOT NULL AND death_t <= t0 + INTERVAL 30 DAY AND (wlst_t IS NULL OR wlst_t > death_t)
  UNION ALL
  SELECT subject_id, 'wlst_30d', date_diff('minute', t0, wlst_t) / 60.0
  FROM ev
  WHERE wlst_t IS NOT NULL AND wlst_t <= t0 + INTERVAL 30 DAY AND (death_t IS NULL OR death_t >= wlst_t)
  UNION ALL
  SELECT subject_id, 'death_or_wlst_30d', date_diff('minute', t0, least(coalesce(death_t, wlst_t), coalesce(wlst_t, death_t))) / 60.0
  FROM ev
  WHERE least(coalesce(death_t, wlst_t), coalesce(wlst_t, death_t)) <= t0 + INTERVAL 30 DAY
),
vit AS (
  SELECT DISTINCT b.stay_id
  FROM base b JOIN icu.chartevents ce ON ce.stay_id = b.stay_id
  WHERE ce.valuenum IS NOT NULL AND ce.charttime >= b.intime AND ce.charttime <= b.intime + INTERVAL 24 HOUR
),
tests AS (
  SELECT * FROM (VALUES ('hb'), ('wbc'), ('plt'), ('rdw'), ('mcv'), ('na'), ('k'), ('cl'), ('hco3'), ('bun'),
    ('cr'), ('glu'), ('ca'), ('mg'), ('phos'), ('tbil'), ('alt'), ('ast'), ('alp'), ('inr'), ('ptt')) AS t(test)
),
labset AS (
  SELECT DISTINCT stay_id, test FROM lab
),
conf AS (
  SELECT x.subject_id, 'vitals_24h' AS item, v.stay_id IS NOT NULL AS available
  FROM expo x LEFT JOIN vit v ON v.stay_id = x.subject_id
  UNION ALL
  SELECT x.subject_id, 'test_' || t.test, s.stay_id IS NOT NULL
  FROM expo x CROSS JOIN tests t
  LEFT JOIN labset s ON s.stay_id = x.subject_id AND s.test = t.test
)
