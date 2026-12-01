cand AS (
  SELECT p.patientunitstayid, p.uniquepid, p.hospitalid, p.hospitaladmitoffset, p.hospitaldischargeoffset,
    p.hospitaldischargestatus, p.hospitaldischargeyear, p.unitdischargeoffset
  FROM eicu.patient p
  WHERE p.unitvisitnumber = 1
    AND TRY_CAST(IF(p.age = '> 89', '90', p.age) AS BIGINT) >= 18
    AND p.apacheadmissiondx IN (
      'CVA, cerebrovascular accident/stroke',
      'Hemorrhage/hematoma, intracranial', 'Hemorrhage/hematoma-intracranial, surgery for',
      'Subarachnoid hemorrhage/intracranial aneurysm', 'Subarachnoid hemorrhage/intracranial aneurysm, surgery for',
      'Subarachnoid hemorrhage/arteriovenous malformation',
      'Head only trauma', 'Head/abdomen trauma', 'Head/chest trauma', 'Head/extremity trauma', 'Head/face trauma',
      'Head/multiple trauma', 'Head/pelvis trauma', 'Head/spinal trauma',
      'Hematoma, subdural', 'Hematoma subdural, surgery for', 'Hematoma, epidural', 'Hematoma-epidural, surgery for',
      'Cardiac arrest (with or without respiratory arrest; for respiratory arrest see Respiratory System)',
      'Nontraumatic coma due to anoxia/ischemia')
  QUALIFY ROW_NUMBER() OVER (PARTITION BY p.uniquepid ORDER BY p.hospitaldischargeyear, p.patienthealthsystemstayid, p.patientunitstayid) = 1
),
cmo AS (
  SELECT g.patientunitstayid, g.cplitemoffset
  FROM eicu.careplangeneral g
  WHERE g.cplgroup = 'Care Limitation' AND g.cplitemvalue = 'Comfort measures only'
    AND g.patientunitstayid IN (SELECT patientunitstayid FROM cand)
),
base AS (
  SELECT c.*, 1440 AS t0
  FROM cand c
  WHERE c.hospitaladmitoffset >= -1440
    AND c.unitdischargeoffset >= 1440
    AND NOT (c.hospitaldischargestatus = 'Expired' AND c.hospitaldischargeoffset <= 1440)
    AND c.patientunitstayid NOT IN (SELECT patientunitstayid FROM cmo WHERE cplitemoffset <= 1440)
),
lab AS (
  SELECT l.patientunitstayid,
    CASE l.labname WHEN 'Hgb' THEN 'hb' WHEN 'WBC x 1000' THEN 'wbc' WHEN 'platelets x 1000' THEN 'plt'
      WHEN 'RDW' THEN 'rdw' WHEN 'MCV' THEN 'mcv' WHEN '-lymphs' THEN 'lymph' WHEN '-polys' THEN 'neut'
      WHEN 'sodium' THEN 'na' WHEN 'potassium' THEN 'k' WHEN 'chloride' THEN 'cl' WHEN 'bicarbonate' THEN 'hco3'
      WHEN 'BUN' THEN 'bun' WHEN 'creatinine' THEN 'cr' WHEN 'glucose' THEN 'glu' WHEN 'calcium' THEN 'ca'
      WHEN 'magnesium' THEN 'mg' WHEN 'phosphate' THEN 'phos' WHEN 'albumin' THEN 'alb'
      WHEN 'total bilirubin' THEN 'tbil' WHEN 'ALT (SGPT)' THEN 'alt' WHEN 'AST (SGOT)' THEN 'ast'
      WHEN 'alkaline phos.' THEN 'alp' WHEN 'PT - INR' THEN 'inr' WHEN 'PTT' THEN 'ptt'
      WHEN 'CRP' THEN 'crp' WHEN 'CRP-hs' THEN 'crp' END AS test
  FROM eicu.lab l
  WHERE l.patientunitstayid IN (SELECT patientunitstayid FROM base)
    AND l.labname IN ('Hgb', 'WBC x 1000', 'platelets x 1000', 'RDW', 'MCV', '-lymphs', '-polys', 'sodium',
      'potassium', 'chloride', 'bicarbonate', 'BUN', 'creatinine', 'glucose', 'calcium', 'magnesium', 'phosphate',
      'albumin', 'total bilirubin', 'ALT (SGPT)', 'AST (SGOT)', 'alkaline phos.', 'PT - INR', 'PTT', 'CRP', 'CRP-hs')
    AND l.labresult IS NOT NULL
    AND l.labresultoffset >= 0 AND l.labresultoffset <= 1440
),
labn AS (
  SELECT patientunitstayid, count(DISTINCT CASE WHEN test IN ('hb', 'wbc', 'plt', 'rdw', 'mcv', 'na', 'k', 'cl', 'hco3', 'bun', 'cr', 'glu', 'ca', 'mg', 'phos', 'tbil', 'alt', 'ast', 'alp', 'inr', 'ptt') THEN test END) AS n_tests FROM lab GROUP BY 1
),
elig AS (
  SELECT patientunitstayid AS subject_id, CAST(hospitaldischargeyear AS VARCHAR) AS era FROM base
),
site AS (
  SELECT patientunitstayid AS subject_id, hospitalid AS site FROM base
),
expo AS (
  SELECT b.patientunitstayid AS subject_id, b.t0, CAST(NULL AS VARCHAR) AS arm
  FROM base b JOIN labn n USING (patientunitstayid)
  WHERE n.n_tests >= 15
),
ev AS (
  SELECT x.subject_id, x.t0,
    CASE WHEN b.hospitaldischargestatus = 'Expired' THEN b.hospitaldischargeoffset END AS death_t,
    (SELECT min(c.cplitemoffset) FROM cmo c WHERE c.patientunitstayid = x.subject_id AND c.cplitemoffset > x.t0) AS wlst_t
  FROM expo x JOIN base b ON b.patientunitstayid = x.subject_id
),
outc AS (
  SELECT subject_id, 'death_ih_no_wlst_30d' AS outcome, (death_t - t0) / 60.0 AS event_h
  FROM ev
  WHERE death_t IS NOT NULL AND death_t <= t0 + 43200 AND (wlst_t IS NULL OR wlst_t > death_t)
  UNION ALL
  SELECT subject_id, 'wlst_30d', (wlst_t - t0) / 60.0
  FROM ev
  WHERE wlst_t IS NOT NULL AND wlst_t <= t0 + 43200 AND (death_t IS NULL OR death_t >= wlst_t)
  UNION ALL
  SELECT subject_id, 'death_or_wlst_ih_30d', (least(coalesce(death_t, wlst_t), coalesce(wlst_t, death_t)) - t0) / 60.0
  FROM ev
  WHERE least(coalesce(death_t, wlst_t), coalesce(wlst_t, death_t)) <= t0 + 43200
),
gcs AS (
  SELECT DISTINCT n.patientunitstayid
  FROM eicu.nursecharting n
  WHERE n.patientunitstayid IN (SELECT patientunitstayid FROM base)
    AND n.nursingchartcelltypevallabel = 'Glasgow coma score' AND n.nursingchartcelltypevalname = 'Motor'
    AND TRY_CAST(n.nursingchartvalue AS DOUBLE) IS NOT NULL
    AND n.nursingchartoffset >= 0 AND n.nursingchartoffset <= 1440
),
tests AS (
  SELECT * FROM (VALUES ('hb'), ('wbc'), ('plt'), ('rdw'), ('mcv'), ('na'), ('k'), ('cl'), ('hco3'), ('bun'),
    ('cr'), ('glu'), ('ca'), ('mg'), ('phos'), ('tbil'), ('alt'), ('ast'), ('alp'), ('inr'), ('ptt')) AS t(test)
),
labset AS (
  SELECT DISTINCT patientunitstayid, test FROM lab
),
conf AS (
  SELECT x.subject_id, 'gcs_motor_24h' AS item, g.patientunitstayid IS NOT NULL AS available
  FROM expo x LEFT JOIN gcs g ON g.patientunitstayid = x.subject_id
  UNION ALL
  SELECT x.subject_id, 'test_' || t.test, s.patientunitstayid IS NOT NULL
  FROM expo x CROSS JOIN tests t
  LEFT JOIN labset s ON s.patientunitstayid = x.subject_id AND s.test = t.test
)
