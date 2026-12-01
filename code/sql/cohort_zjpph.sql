adm AS (
  SELECT patient_SN, Hospital_ID_linked AS hid, StatusOnDischarge, Discharge_DateTime,
    row_number() OVER (PARTITION BY patient_SN ORDER BY Hospital_ID_linked) AS rn
  FROM zjpph.admissions
  WHERE Hospital_ID_linked IS NOT NULL AND Age_cut <> '(0,18]'
    AND Hospital_ID_linked IN (
      SELECT Hospital_ID FROM zjpph.diagnosis
      WHERE regexp_matches(upper(replace(coalesce(ICD10_code, ''), '.', '')), '^(I60|I61|I63|I46|G931)')
         OR (upper(replace(coalesce(ICD10_code, ''), '.', '')) LIKE 'S06%'
             AND upper(replace(coalesce(ICD10_code, ''), '.', '')) NOT LIKE 'S060%'))
),
cand AS (
  SELECT * FROM adm WHERE rn = 1
),
tr AS (
  SELECT * FROM zjpph.hospitaltransfer WHERE Hospital_ID IN (SELECT hid FROM cand)
),
icu_marks AS (
  SELECT o.Hospital_ID AS hid, o.MedOrder_Start_DateTime AS t
  FROM zjpph.medorder o
  WHERE (o.MedOrder_DESC LIKE '特级护理%' OR o.MedOrder_DESC LIKE 'ICU护理常规%')
    AND o.Hospital_ID IN (SELECT hid FROM cand)
  UNION ALL
  SELECT Hospital_ID, TransferIn_DateTime FROM tr
  WHERE TransferTo_Dept_Eng IN ('ICU', 'Department of critical medicine', 'Emergency medical department', 'Emergency Department')
  UNION ALL
  SELECT Hospital_ID, 0.0 FROM (
    SELECT Hospital_ID, arg_min(TransferFrom_Dept_Eng, TransferOut_DateTime) AS first_from FROM tr GROUP BY Hospital_ID
  ) f
  WHERE f.first_from IN ('ICU', 'Department of critical medicine', 'Emergency medical department', 'Emergency Department')
),
icu_start AS (
  SELECT hid, min(t) AS icu_t FROM icu_marks WHERE t BETWEEN -1 AND 1 GROUP BY hid
),
autodc AS (
  SELECT o.Hospital_ID AS hid, min(o.MedOrder_Start_DateTime) AS t
  FROM zjpph.medorder o
  WHERE o.MedOrder_DESC LIKE '%自动出院%' AND o.MedOrder_Start_DateTime >= -1
    AND o.Hospital_ID IN (SELECT hid FROM cand)
  GROUP BY o.Hospital_ID
),
base AS (
  SELECT c.*, s.icu_t, s.icu_t + 1 AS t0, d.t AS autodc_t
  FROM cand c JOIN icu_start s USING (hid) LEFT JOIN autodc d USING (hid)
  WHERE c.Discharge_DateTime > s.icu_t + 1
    AND (d.t IS NULL OR d.t > s.icu_t + 1)
),
lab AS (
  SELECT b.hid,
    CASE WHEN l.Lab_itemName_Eng = 'hemoglobin' AND l.Lab_SampleName IN ('Whole Blood', 'Arterial blood', 'veinal blood') THEN 'hb'
         WHEN l.Lab_itemName_Eng = 'White blood cell count' THEN 'wbc'
         WHEN l.Lab_itemName_Eng = 'platelet count' THEN 'plt'
         WHEN l.Lab_itemName_Eng = 'Red blood cell distribution width' THEN 'rdw'
         WHEN l.Lab_itemName_Eng = 'Average red blood cell volume' THEN 'mcv'
         WHEN l.Lab_itemName_Eng IN ('Lymphocyte count', 'Absolute number of lymphocytes', 'Lymphocyte classification') THEN 'lymph'
         WHEN l.Lab_itemName_Eng IN ('Neutrophil count', 'Classification of neutrophils') THEN 'neut'
         WHEN l.Lab_itemName_Eng = 'carbon dioxide' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'hco3'
         WHEN l.Lab_itemName_Eng IN ('Total carbon dioxide', 'Actual bicarbonate') THEN 'hco3'
         WHEN l.Lab_itemName_Eng = 'urea' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'bun'
         WHEN l.Lab_itemName_Eng = 'creatinine' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'cr'
         WHEN l.Lab_itemName_Eng = 'glucose'
              AND l.Lab_SampleName IN ('serum', 'plasma', 'Whole Blood', 'Arterial blood', 'veinal blood') THEN 'glu'
         WHEN l.Lab_itemName_Eng = 'calcium' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'ca'
         WHEN l.Lab_itemName_Eng = 'phosphorus' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'phos'
         WHEN l.Lab_itemName_Eng = 'albumin' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'alb'
         WHEN l.Lab_itemName_Eng = 'total bilirubin' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'tbil'
         WHEN l.Lab_itemName_Eng = 'Alanine aminotransferase' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'alt'
         WHEN l.Lab_itemName_Eng = 'Aspartate aminotransferase' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'ast'
         WHEN l.Lab_itemName_Eng = 'alkaline phosphatase' AND l.Lab_SampleName IN ('serum', 'plasma') THEN 'alp'
         WHEN l.Lab_itemName_Eng = 'International standardization ratio' THEN 'inr'
         WHEN l.Lab_itemName_Eng = 'Partial thromboplastin time' THEN 'ptt'
         WHEN l.Lab_itemName_Eng = 'Hypersensitivity C-reactive protein' THEN 'crp'
    END AS test
  FROM base b JOIN zjpph.lab l ON l.Hospital_ID = b.hid
  WHERE TRY_CAST(l.Lab_results AS DOUBLE) IS NOT NULL
    AND coalesce(l.LabSampleCollect_DateTime, l.Lab_DateTime) BETWEEN b.icu_t AND b.icu_t + 1
),
labn AS (
  SELECT hid, count(DISTINCT CASE WHEN test IN ('hb', 'wbc', 'plt', 'rdw', 'mcv', 'na', 'k', 'cl', 'hco3', 'bun', 'cr', 'glu', 'ca', 'mg', 'phos', 'tbil', 'alt', 'ast', 'alp', 'inr', 'ptt') THEN test END) AS n_tests FROM lab WHERE test IS NOT NULL GROUP BY hid
),
elig AS (
  SELECT hid AS subject_id, 'ZJPPH, one era (no calendar dates)' AS era FROM base
),
expo AS (
  SELECT b.hid AS subject_id, CAST(b.t0 AS DOUBLE) AS t0, CAST(NULL AS VARCHAR) AS arm
  FROM base b JOIN labn n USING (hid)
  WHERE n.n_tests >= 15
),
ev AS (
  SELECT x.subject_id, x.t0,
    CASE WHEN b.StatusOnDischarge = 'Dead' THEN b.Discharge_DateTime END AS death_t,
    least(CASE WHEN b.StatusOnDischarge = 'Discharge against medical order' THEN b.Discharge_DateTime END,
          b.autodc_t) AS termdc_t,
    CASE WHEN b.StatusOnDischarge = 'Not cured' THEN b.Discharge_DateTime END AS notcured_t
  FROM expo x JOIN base b ON b.hid = x.subject_id
),
outc AS (
  SELECT subject_id, 'death_no_termdc_30d' AS outcome, (death_t - t0) * 24 AS event_h
  FROM ev
  WHERE death_t IS NOT NULL AND death_t - t0 <= 30 AND (termdc_t IS NULL OR termdc_t > death_t)
  UNION ALL
  SELECT subject_id, 'termdc_30d', (termdc_t - t0) * 24
  FROM ev
  WHERE termdc_t IS NOT NULL AND termdc_t - t0 <= 30 AND (death_t IS NULL OR death_t >= termdc_t)
  UNION ALL
  SELECT subject_id, 'death_or_termdc_30d', (least(coalesce(death_t, termdc_t), coalesce(termdc_t, death_t)) - t0) * 24
  FROM ev
  WHERE least(coalesce(death_t, termdc_t), coalesce(termdc_t, death_t)) - t0 <= 30
  UNION ALL
  SELECT subject_id, 'notcured_30d', (notcured_t - t0) * 24
  FROM ev
  WHERE notcured_t IS NOT NULL AND notcured_t - t0 <= 30
),
ct AS (
  SELECT DISTINCT b.hid
  FROM base b JOIN zjpph.examreport_linked e ON e.Hospital_ID_linked = b.hid
  WHERE e.ExamReport_Category = 'CT' AND e.ExamReport_DateTime BETWEEN b.icu_t AND b.icu_t + 1
),
tests AS (
  SELECT * FROM (VALUES ('hb'), ('wbc'), ('plt'), ('rdw'), ('mcv'), ('na'), ('k'), ('cl'), ('hco3'), ('bun'),
    ('cr'), ('glu'), ('ca'), ('mg'), ('phos'), ('tbil'), ('alt'), ('ast'), ('alp'), ('inr'), ('ptt')) AS t(test)
),
labset AS (
  SELECT DISTINCT hid, test FROM lab WHERE test IS NOT NULL
),
conf AS (
  SELECT x.subject_id, 'ct_24h' AS item, c.hid IS NOT NULL AS available
  FROM expo x LEFT JOIN ct c ON c.hid = x.subject_id
  UNION ALL
  SELECT x.subject_id, 'test_' || t.test, s.hid IS NOT NULL
  FROM expo x CROSS JOIN tests t
  LEFT JOIN labset s ON s.hid = x.subject_id AND s.test = t.test
)
