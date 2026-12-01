c AS (
  SELECT c.CaseID, c.PatientID, c.AdmissionYear, c.ICUOffset, c.OffsetOfDeath, c.AgeOnAdmission, c.TimeOfStay,
    upper(replace(coalesce(c.ICD10Main, ''), '.', '')) AS icd, r.ReferenceValue AS site,
    row_number() OVER (PARTITION BY c.PatientID ORDER BY coalesce(c.OffsetAfterFirstAdmission, 0), c.CaseID) AS rn
  FROM sicdb.cases c LEFT JOIN sicdb.d_references r ON r.ReferenceGlobalID = c.SurgicalSite
  WHERE regexp_matches(upper(replace(coalesce(c.ICD10Main, ''), '.', '')), '^(I60|I61|I63|I46|G931)')
     OR (upper(replace(coalesce(c.ICD10Main, ''), '.', '')) LIKE 'S06%' AND upper(replace(coalesce(c.ICD10Main, ''), '.', '')) NOT LIKE 'S060%')
     OR r.ReferenceValue = 'Trauma: SHT'
),
base AS (
  SELECT c.*, coalesce(c.ICUOffset, 0) + 86400 AS t0
  FROM c
  WHERE c.rn = 1 AND c.AgeOnAdmission >= 18
    AND c.TimeOfStay >= 86400
    AND (c.OffsetOfDeath IS NULL OR c.OffsetOfDeath > coalesce(c.ICUOffset, 0) + 86400)
),
lab AS (
  SELECT b.CaseID,
    CASE WHEN l.LaboratoryID = 289 THEN 'hb' WHEN l.LaboratoryID = 301 THEN 'wbc' WHEN l.LaboratoryID IN (314, 315) THEN 'plt'
         WHEN l.LaboratoryID = 3119 THEN 'rdw' WHEN l.LaboratoryID = 286 THEN 'mcv' WHEN l.LaboratoryID IN (223, 302) THEN 'lymph'
         WHEN l.LaboratoryID IN (230, 308) THEN 'neut' WHEN l.LaboratoryID = 469 THEN 'na' WHEN l.LaboratoryID IN (463, 685) THEN 'k'
         WHEN l.LaboratoryID IN (450, 683) THEN 'cl' WHEN l.LaboratoryID IN (456, 451, 666) THEN 'hco3' WHEN l.LaboratoryID = 355 THEN 'bun'
         WHEN l.LaboratoryID IN (367, 368) THEN 'cr' WHEN l.LaboratoryID IN (348, 656) THEN 'glu' WHEN l.LaboratoryID = 457 THEN 'ca'
         WHEN l.LaboratoryID = 468 THEN 'mg' WHEN l.LaboratoryID = 471 THEN 'phos' WHEN l.LaboratoryID = 287 THEN 'alb'
         WHEN l.LaboratoryID = 333 THEN 'tbil' WHEN l.LaboratoryID = 617 THEN 'alt' WHEN l.LaboratoryID = 616 THEN 'ast'
         WHEN l.LaboratoryID = 609 THEN 'alp' WHEN l.LaboratoryID IN (3128, 243) THEN 'inr' WHEN l.LaboratoryID = 597 THEN 'ptt'
         WHEN l.LaboratoryID IN (341, 351) THEN 'crp' END AS test
  FROM base b JOIN sicdb.laboratory l ON l.CaseID = b.CaseID
  WHERE l.LaboratoryID IN (289, 301, 314, 315, 3119, 286, 223, 302, 230, 308, 469, 463, 450, 456, 451, 355, 367, 368, 348,
                           457, 468, 471, 287, 333, 617, 616, 609, 3128, 243, 597, 341, 351, 656, 666, 683, 685)
    AND l.LaboratoryValue IS NOT NULL
    AND l.Offset >= coalesce(b.ICUOffset, 0) AND l.Offset <= coalesce(b.ICUOffset, 0) + 86400
),
labn AS (
  SELECT CaseID, count(DISTINCT CASE WHEN test IN ('hb', 'wbc', 'plt', 'rdw', 'mcv', 'na', 'k', 'cl', 'hco3', 'bun', 'cr', 'glu', 'ca', 'mg', 'phos', 'tbil', 'alt', 'ast', 'alp', 'inr', 'ptt') THEN test END) AS n_tests FROM lab GROUP BY 1
),
elig AS (
  SELECT CaseID AS subject_id, CAST(AdmissionYear AS VARCHAR) AS era FROM base
),
expo AS (
  SELECT b.CaseID AS subject_id, b.t0, CAST(NULL AS VARCHAR) AS arm
  FROM base b JOIN labn n USING (CaseID)
  WHERE n.n_tests >= 15
),
outc AS (
  SELECT x.subject_id, 'death_no_wlst_30d' AS outcome, (b.OffsetOfDeath - x.t0) / 3600.0 AS event_h
  FROM expo x JOIN base b ON b.CaseID = x.subject_id
  WHERE b.OffsetOfDeath IS NOT NULL AND b.OffsetOfDeath - x.t0 <= 30 * 86400
),
aline AS (
  SELECT DISTINCT b.CaseID
  FROM base b JOIN sicdb.data_range d ON d.CaseID = b.CaseID
  WHERE d.DataID = (SELECT ReferenceGlobalID FROM sicdb.d_references WHERE ReferenceName = 'Line' AND ReferenceValue = 'ArterialLine')
    AND d.Offset <= coalesce(b.ICUOffset, 0) + 86400 AND coalesce(d.OffsetEnd, d.Offset) >= coalesce(b.ICUOffset, 0)
),
tests AS (
  SELECT * FROM (VALUES ('hb'), ('wbc'), ('plt'), ('rdw'), ('mcv'), ('na'), ('k'), ('cl'), ('hco3'), ('bun'),
    ('cr'), ('glu'), ('ca'), ('mg'), ('phos'), ('tbil'), ('alt'), ('ast'), ('alp'), ('inr'), ('ptt')) AS t(test)
),
labset AS (
  SELECT DISTINCT CaseID, test FROM lab
),
conf AS (
  SELECT x.subject_id, 'arterial_line_24h' AS item, a.CaseID IS NOT NULL AS available
  FROM expo x LEFT JOIN aline a ON a.CaseID = x.subject_id
  UNION ALL
  SELECT x.subject_id, 'test_' || t.test, s.CaseID IS NOT NULL
  FROM expo x CROSS JOIN tests t
  LEFT JOIN labset s ON s.CaseID = x.subject_id AND s.test = t.test
)
