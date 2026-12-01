dx AS (
  SELECT DISTINCT admissionid
  FROM aumc.listitems
  WHERE (itemid IN (13128, 13131) AND value IN ('Aneurysma Coiling bij SAB', 'Aneurysma chir. bij S.A.H.  ',
           'Aneurysma chir. bij SAB', 'S.A.B.', 'Vaatspasme protocol', 'Intracerebraal haematoom', 'Epiduraal haematoom',
           'Subduraal haematoom', 'Subduraal haematoom _OLD_1'))
     OR (itemid = 13124 AND value IN ('Hoofdtrauma (niet operatief)', 'Hoofdtrauma (operatief)'))
     OR (itemid = 13130 AND value = 'Neurochirurgisch Trauma')
     OR (itemid = 13133 AND value = 'Na reanimatie')
     OR (itemid = 17004 AND value IN ('CVA, cerebrovascular accident/stroke', 'Hematoma, epidural', 'Hematoma, subdural',
           'Hemorrhage/hematoma, intracranial', 'Nontraumatic coma due to anoxia/ischemia',
           'Subarachnoid hemorrhage/arteriovenous malformation', 'Subarachnoid hemorrhage/intracranial aneurysm'))
     OR (itemid = 17014 AND value IN ('Hematoma, epidural, surgery for', 'Hematoma, subdural, surgery for',
           'Hemorrhage/hematoma-intracranial, surgery for', 'Subarachnoid hemorrhage/intracranial aneurysm, surgery for'))
     OR (itemid = 17007 AND value IN ('Head (CNS) only trauma', 'Head/abdomen trauma', 'Head/chest trauma',
           'Head/extremity trauma', 'Head/face trauma', 'Head/multiple trauma', 'Head/pelvis trauma', 'Head/spinal trauma'))
     OR (itemid IN (16998, 17008) AND value LIKE 'Cardiac arrest (with or without respiratory arrest;%')
),
first_abi AS (
  SELECT a.*, row_number() OVER (PARTITION BY a.patientid ORDER BY a.admissioncount, a.admissionid) AS rn
  FROM aumc.admissions a JOIN dx USING (admissionid)
  WHERE a.location IN ('IC', 'IC&MC', 'MC&IC')
),
cand AS (
  SELECT * FROM first_abi WHERE rn = 1
),
beleid AS (
  SELECT l.admissionid, l.measuredat
  FROM aumc.listitems l
  WHERE l.itemid = 10673 AND l.value = 'III' AND l.admissionid IN (SELECT admissionid FROM cand)
),
base AS (
  SELECT c.*, c.admittedat + 24 * CAST(3600000 AS BIGINT) AS t0
  FROM cand c
  WHERE c.dischargedat >= c.admittedat + 24 * CAST(3600000 AS BIGINT)
    AND (c.dateofdeath IS NULL OR c.dateofdeath > c.admittedat + 24 * CAST(3600000 AS BIGINT))
    AND c.admissionid NOT IN (SELECT admissionid FROM beleid b2 JOIN cand c2 USING (admissionid)
                              WHERE b2.measuredat <= c2.admittedat + 24 * CAST(3600000 AS BIGINT))
),
lab AS (
  SELECT n.admissionid,
    CASE WHEN n.itemid IN (6778, 9960) THEN 'hb' WHEN n.itemid IN (6779, 9965) THEN 'wbc'
         WHEN n.itemid IN (6797, 9964, 10409) THEN 'plt' WHEN n.itemid = 18952 THEN 'rdw' WHEN n.itemid = 9968 THEN 'mcv'
         WHEN n.itemid IN (6780, 6781, 11846, 14258) THEN 'lymph' WHEN n.itemid IN (6786, 11856, 14254) THEN 'neut'
         WHEN n.itemid IN (6840, 9924) THEN 'na' WHEN n.itemid IN (6835, 9927) THEN 'k'
         WHEN n.itemid IN (6819, 9930) THEN 'cl' WHEN n.itemid IN (6810, 9992) THEN 'hco3'
         WHEN n.itemid IN (6850, 9943) THEN 'bun' WHEN n.itemid IN (6836, 9941, 14216) THEN 'cr'
         WHEN n.itemid IN (6833, 9947) THEN 'glu' WHEN n.itemid IN (6817, 9933) THEN 'ca'
         WHEN n.itemid IN (6839, 9952) THEN 'mg' WHEN n.itemid IN (6828, 9935) THEN 'phos'
         WHEN n.itemid IN (6801, 9975) THEN 'alb' WHEN n.itemid IN (6813, 9945) THEN 'tbil'
         WHEN n.itemid IN (6800, 11978) THEN 'alt' WHEN n.itemid IN (6806, 11990) THEN 'ast'
         WHEN n.itemid IN (6803, 11984) THEN 'alp' WHEN n.itemid IN (6789, 11893, 11894, 7821) THEN 'inr'
         WHEN n.itemid IN (11944, 17982) THEN 'ptt' WHEN n.itemid IN (6825, 10079) THEN 'crp' END AS test
  FROM aumc.numericitems n
  JOIN base b ON b.admissionid = n.admissionid
  WHERE n.itemid IN (6778, 9960, 6779, 9965, 6797, 9964, 10409, 18952, 9968, 6780, 6781, 11846, 14258, 6786, 11856,
                     14254, 6840, 9924, 6835, 9927, 6819, 9930, 6810, 9992, 6850, 9943, 6836, 9941, 14216, 6833, 9947,
                     6817, 9933, 6839, 9952, 6828, 9935, 6801, 9975, 6813, 9945, 6800, 11978, 6806, 11990, 6803, 11984,
                     6789, 11893, 11894, 7821, 11944, 17982, 6825, 10079)
    AND n.value IS NOT NULL
    AND n.measuredat >= b.admittedat AND n.measuredat <= b.admittedat + 24 * CAST(3600000 AS BIGINT)
),
labn AS (
  SELECT admissionid, count(DISTINCT CASE WHEN test IN ('hb', 'wbc', 'plt', 'rdw', 'mcv', 'na', 'k', 'cl', 'hco3', 'bun', 'cr', 'glu', 'ca', 'mg', 'phos', 'tbil', 'alt', 'ast', 'alp', 'inr', 'ptt') THEN test END) AS n_tests FROM lab GROUP BY 1
),
elig AS (
  SELECT admissionid AS subject_id, admissionyeargroup AS era FROM base
),
expo AS (
  SELECT b.admissionid AS subject_id, b.t0, CAST(NULL AS VARCHAR) AS arm
  FROM base b JOIN labn n USING (admissionid)
  WHERE n.n_tests >= 15
),
ev AS (
  SELECT x.subject_id, x.t0, b.dateofdeath AS death_t,
    (SELECT min(z.measuredat) FROM beleid z WHERE z.admissionid = x.subject_id AND z.measuredat > x.t0) AS wlst_t
  FROM expo x JOIN base b ON b.admissionid = x.subject_id
),
outc AS (
  SELECT subject_id, 'death_no_wlst_30d' AS outcome, (death_t - t0) / 3600000.0 AS event_h
  FROM ev
  WHERE death_t IS NOT NULL AND death_t <= t0 + 30 * CAST(86400000 AS BIGINT) AND (wlst_t IS NULL OR wlst_t > death_t)
  UNION ALL
  SELECT subject_id, 'wlst_30d', (wlst_t - t0) / 3600000.0
  FROM ev
  WHERE wlst_t IS NOT NULL AND wlst_t <= t0 + 30 * CAST(86400000 AS BIGINT) AND (death_t IS NULL OR death_t >= wlst_t)
  UNION ALL
  SELECT subject_id, 'death_or_wlst_30d', (least(coalesce(death_t, wlst_t), coalesce(wlst_t, death_t)) - t0) / 3600000.0
  FROM ev
  WHERE least(coalesce(death_t, wlst_t), coalesce(wlst_t, death_t)) <= t0 + 30 * CAST(86400000 AS BIGINT)
),
gcs AS (
  SELECT DISTINCT l.admissionid
  FROM aumc.listitems l JOIN base b ON b.admissionid = l.admissionid
  WHERE l.itemid = 6734 AND l.value IS NOT NULL
    AND l.measuredat >= b.admittedat AND l.measuredat <= b.admittedat + 24 * CAST(3600000 AS BIGINT)
),
tests AS (
  SELECT * FROM (VALUES ('hb'), ('wbc'), ('plt'), ('rdw'), ('mcv'), ('na'), ('k'), ('cl'), ('hco3'), ('bun'),
    ('cr'), ('glu'), ('ca'), ('mg'), ('phos'), ('tbil'), ('alt'), ('ast'), ('alp'), ('inr'), ('ptt')) AS t(test)
),
labset AS (
  SELECT DISTINCT admissionid, test FROM lab
),
conf AS (
  SELECT x.subject_id, 'gcs_motor_24h' AS item, g.admissionid IS NOT NULL AS available
  FROM expo x LEFT JOIN gcs g ON g.admissionid = x.subject_id
  UNION ALL
  SELECT x.subject_id, 'test_' || t.test, s.admissionid IS NOT NULL
  FROM expo x CROSS JOIN tests t
  LEFT JOIN labset s ON s.admissionid = x.subject_id AND s.test = t.test
)
