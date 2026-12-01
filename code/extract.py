import os
import re
import subprocess
import sys
import time

from common import DATA, SQL_DIR, WORK, CODE_DIR

sys.path.insert(0, os.path.join(CODE_DIR, "tools", "helpers"))
from mimic_local import connect

PATHS = {
    "mimiciv": os.path.join(DATA, "mimiciv"),
    "eicu": os.path.join(DATA, "eicu"),
    "carevue": os.path.join(WORK, "carevue_extract"),
    "aumc": os.path.join(DATA, "aumc"),
    "nwicu": os.path.join(DATA, "nwicu"),
    "sicdb": os.path.join(DATA, "sicdb"),
    "jinhua": os.path.join(DATA, "jinhua"),
    "zjpph": os.path.join(DATA, "zjpph"),
}
CAREVUE_SRC = os.path.join(DATA, "carevue")
CAREVUE_PARQUET = os.path.join(DATA, "carevue", "parquet")
COHORT_SQL = {"mimiciv": "cohort_mimiciv.sql", "eicu": "cohort_eicu.sql", "carevue": "cohort_carevue.sql",
         "aumc": "cohort_aumc.sql", "nwicu": "cohort_nwicu.sql", "sicdb": "cohort_sicdb.sql",
         "jinhua": "cohort_jinhua.sql", "zjpph": "cohort_zjpph.sql",
         "jinhua_i62": "cohort_jinhua_i62.sql"}
ID = {"mimiciv": "stay_id", "eicu": "patientunitstayid", "carevue": "stay_id", "aumc": "admissionid", "nwicu": "stay_id",
      "sicdb": "CaseID", "jinhua": "hadm_id", "zjpph": "hid", "jinhua_i62": "hadm_id"}

US_REF = "l.ref_range_lower AS ref_lo, l.ref_range_upper AS ref_hi"
NO_REF = "CAST(NULL AS DOUBLE) AS ref_lo, CAST(NULL AS DOUBLE) AS ref_hi"
LAB_EXTRA = {
    "mimiciv": f"l.valuenum AS val, l.valueuom AS unit, l.flag AS flag, date_diff('second', b.intime, l.charttime) / 60.0 AS tmin, CAST(l.itemid AS VARCHAR) AS item, {US_REF}",
    "nwicu": f"l.valuenum AS val, l.valueuom AS unit, l.flag AS flag, date_diff('second', b.intime, l.charttime) / 60.0 AS tmin, CAST(l.itemid AS VARCHAR) AS item, {US_REF}",
    "carevue": f"l.valuenum AS val, l.valueuom AS unit, l.flag AS flag, date_diff('second', b.intime, l.charttime) / 60.0 AS tmin, CAST(l.itemid AS VARCHAR) AS item, {NO_REF}",
    "eicu": f"TRY_CAST(l.labresult AS DOUBLE) AS val, l.labmeasurenamesystem AS unit, CAST(NULL AS VARCHAR) AS flag, CAST(l.labresultoffset AS DOUBLE) AS tmin, l.labname AS item, {NO_REF}",
    "aumc": f"CAST(n.value AS DOUBLE) AS val, n.unit AS unit, CAST(NULL AS VARCHAR) AS flag, (n.measuredat - b.admittedat) / 60000.0 AS tmin, CAST(n.itemid AS VARCHAR) AS item, {NO_REF}",
    "sicdb": f"CAST(l.LaboratoryValue AS DOUBLE) AS val, CAST(NULL AS VARCHAR) AS unit, CAST(NULL AS VARCHAR) AS flag, (l.Offset - coalesce(b.ICUOffset, 0)) / 60.0 AS tmin, CAST(l.LaboratoryID AS VARCHAR) AS item, {NO_REF}",
    "jinhua": f"TRY_CAST(l.test_results_quantitative AS DOUBLE) AS val, l.inspection_entity AS unit, CAST(l.abnormal_status AS VARCHAR) AS flag, CAST(coalesce(l.test_specimen_time_base, l.report_time_base) - b.icu_t AS DOUBLE) AS tmin, l.inspection_name AS item, {NO_REF}",
    "zjpph": ("TRY_CAST(l.Lab_results AS DOUBLE) AS val, l.Unit_measure AS unit, CAST(NULL AS VARCHAR) AS flag, "
              "(coalesce(l.LabSampleCollect_DateTime, l.Lab_DateTime) - b.icu_t) * 1440.0 AS tmin, "
              "l.Lab_itemName_Eng || ' | ' || coalesce(l.Lab_SampleName, '') || CASE WHEN l.Lab_itemName = '二氧化碳总量' THEN "
              "' | sb=' || coalesce(CAST((SELECT max(TRY_CAST(s.Lab_results AS DOUBLE)) FROM zjpph.lab s "
              "WHERE s.Hospital_ID = l.Hospital_ID AND s.LabSampleCollect_DateTime = l.LabSampleCollect_DateTime "
              "AND s.Lab_SampleName = l.Lab_SampleName AND s.Lab_itemName = '标准碳酸氢盐') AS VARCHAR), '') ELSE '' END AS item, "
              f"{NO_REF}"),
}
EDITS = {
    "aumc": [("WHEN n.itemid IN (6789, 11893, 11894, 7821) THEN 'inr'", "WHEN n.itemid IN (11893, 11894) THEN 'inr'")],
    "sicdb": [("WHEN l.LaboratoryID IN (3128, 243) THEN 'inr'", "WHEN l.LaboratoryID = 3128 THEN 'inr'")],
}

ICD_CORE = """max(CASE WHEN d.seq_num <= 3 AND ((d.icd_version = 10 AND d.icd_code LIKE 'I63%')
      OR (d.icd_version = 9 AND d.icd_code IN ('43301','43311','43321','43331','43381','43391','43401','43411','43491'))) THEN 1 ELSE 0 END) AS is_isch,
    max(CASE WHEN d.seq_num <= 3 AND ((d.icd_version = 10 AND d.icd_code LIKE 'I61%') OR (d.icd_version = 9 AND d.icd_code LIKE '431%')) THEN 1 ELSE 0 END) AS is_ich,
    max(CASE WHEN d.seq_num <= 3 AND ((d.icd_version = 10 AND d.icd_code LIKE 'I60%') OR (d.icd_version = 9 AND d.icd_code LIKE '430%')) THEN 1 ELSE 0 END) AS is_sah,
    max(CASE WHEN d.seq_num <= 3 AND ((d.icd_version = 10 AND d.icd_code LIKE 'S06%' AND d.icd_code NOT LIKE 'S060%')
      OR (d.icd_version = 9 AND (d.icd_code LIKE '851%' OR d.icd_code LIKE '852%' OR d.icd_code LIKE '853%' OR d.icd_code LIKE '854%'))) THEN 1 ELSE 0 END) AS is_tbi,
    max(CASE WHEN (d.icd_version = 10 AND (d.icd_code LIKE 'I46%' OR d.icd_code = 'G931')) OR (d.icd_version = 9 AND d.icd_code IN ('4275', '3481')) THEN 1 ELSE 0 END) AS is_arrest"""

ICD9_CORE = """max(CASE WHEN d.seq_num <= 3 AND d.icd9_code IN ('43301','43311','43321','43331','43381','43391','43401','43411','43491') THEN 1 ELSE 0 END) AS is_isch,
    max(CASE WHEN d.seq_num <= 3 AND d.icd9_code LIKE '431%' THEN 1 ELSE 0 END) AS is_ich,
    max(CASE WHEN d.seq_num <= 3 AND d.icd9_code LIKE '430%' THEN 1 ELSE 0 END) AS is_sah,
    max(CASE WHEN d.seq_num <= 3 AND (d.icd9_code LIKE '851%' OR d.icd9_code LIKE '852%' OR d.icd9_code LIKE '853%' OR d.icd9_code LIKE '854%') THEN 1 ELSE 0 END) AS is_tbi,
    max(CASE WHEN d.icd9_code IN ('4275', '3481') THEN 1 ELSE 0 END) AS is_arrest"""

COMMON_TAIL_NULLS = "CAST(NULL AS DOUBLE) AS h_termdc, CAST(NULL AS INTEGER) AS notcured, CAST(NULL AS INTEGER) AS td_lifesupport"

EXTRA = {
    "mimiciv": f"""
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.stay_id),
demo AS (SELECT i.stay_id, p.gender AS sex, p.anchor_age + (extract(year FROM i.admittime) - p.anchor_year) AS age
         FROM inc i JOIN hosp.patients p ON p.subject_id = i.subject_id),
abit AS (SELECT i.stay_id, {ICD_CORE} FROM inc i JOIN hosp.diagnoses_icd d ON d.hadm_id = i.hadm_id GROUP BY i.stay_id),
gcsm AS (SELECT i.stay_id, min(ce.valuenum) AS gcs_motor FROM inc i JOIN icu.chartevents ce ON ce.stay_id = i.stay_id
         WHERE ce.itemid = 223901 AND ce.valuenum IS NOT NULL AND ce.charttime >= i.intime AND ce.charttime <= i.t0 GROUP BY 1),
vent AS (SELECT DISTINCT i.stay_id FROM inc i JOIN derived.ventilation v ON v.stay_id = i.stay_id
         WHERE v.ventilation_status IN ('InvasiveVent', 'Tracheostomy') AND v.starttime <= i.t0 AND v.endtime >= i.intime),
vaso AS (SELECT DISTINCT i.stay_id FROM inc i JOIN icu.inputevents ie ON ie.stay_id = i.stay_id
         WHERE ie.itemid IN (221906, 221289, 229617, 222315, 221749, 221662) AND ie.starttime <= i.t0 AND ie.endtime >= i.intime),
inten AS (SELECT i.stay_id, count(DISTINCT l.itemid) AS n_items, count(DISTINCT l.charttime) AS n_draws
          FROM inc i JOIN hosp.labevents l ON l.subject_id = i.subject_id
          WHERE l.charttime >= i.intime AND l.charttime <= i.t0 AND (l.valuenum IS NOT NULL OR l.value IS NOT NULL) GROUP BY 1),
palc AS (SELECT i.stay_id, min(ce.charttime) AS t FROM inc i JOIN icu.chartevents ce ON ce.stay_id = i.stay_id
         WHERE ce.itemid BETWEEN 229150 AND 229155 AND ce.charttime > i.t0 GROUP BY 1),
palp AS (SELECT i.stay_id, min(p.ordertime) AS t FROM inc i JOIN hosp.poe p ON p.hadm_id = i.hadm_id
         WHERE p.order_type = 'Consults' AND p.order_subtype ILIKE 'Palliative Care%' AND p.ordertime > i.t0 GROUP BY 1)""",
    "carevue": f"""
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.stay_id),
demo AS (SELECT i.stay_id, p.gender AS sex, date_diff('day', CAST(p.dob AS TIMESTAMP), i.admittime) / 365.25 AS age
         FROM inc i JOIN hosp.patients p ON p.subject_id = i.subject_id),
abit AS (SELECT i.stay_id, {ICD9_CORE} FROM inc i JOIN hosp.diagnoses_icd d ON d.hadm_id = i.hadm_id GROUP BY i.stay_id),
gcsm AS (SELECT i.stay_id, min(ce.valuenum) AS gcs_motor FROM inc i JOIN icu.chartevents ce ON ce.hadm_id = i.hadm_id
         WHERE ce.itemid = 454 AND ce.valuenum IS NOT NULL AND ce.charttime >= i.intime AND ce.charttime <= i.t0 GROUP BY 1),
vent AS (SELECT DISTINCT i.stay_id FROM inc i JOIN icu.chartevents ce ON ce.hadm_id = i.hadm_id
         WHERE ce.charttime >= i.intime AND ce.charttime <= i.t0
           AND ((ce.itemid = 720 AND ce.value IS NOT NULL AND ce.value <> 'Other/Remarks') OR (ce.itemid = 467 AND ce.value = 'Ventilator')
                OR (ce.itemid = 683 AND ce.valuenum IS NOT NULL))),
vaso AS (SELECT DISTINCT i.stay_id FROM inc i JOIN icu.inputevents_cv v ON v.hadm_id = i.hadm_id
         WHERE v.itemid IN (30047, 30120, 30044, 30119, 30309, 30051, 30127, 30128, 30043, 30307)
           AND v.charttime >= i.intime AND v.charttime <= i.t0 AND coalesce(v.rate, v.amount, 1) > 0),
inten AS (SELECT i.stay_id, count(DISTINCT l.itemid) AS n_items, count(DISTINCT l.charttime) AS n_draws
          FROM inc i JOIN hosp.labevents l ON l.subject_id = i.subject_id
          WHERE l.charttime >= i.intime AND l.charttime <= i.t0 AND (l.valuenum IS NOT NULL OR l.value IS NOT NULL) GROUP BY 1)""",
    "nwicu": f"""
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.stay_id),
demo AS (SELECT i.stay_id, p.gender AS sex, p.anchor_age + (extract(year FROM i.admittime) - p.anchor_year) AS age
         FROM inc i JOIN hosp.patients p ON p.subject_id = i.subject_id),
abit AS (SELECT i.stay_id, {ICD_CORE} FROM inc i JOIN hosp.diagnoses_icd d ON d.hadm_id = i.hadm_id GROUP BY i.stay_id),
sbp AS (SELECT i.stay_id, min(ce.valuenum) AS sbp_min FROM inc i JOIN icu.chartevents ce ON ce.stay_id = i.stay_id
        WHERE ce.itemid = 320179 AND ce.valuenum BETWEEN 30 AND 300 AND ce.charttime >= i.intime AND ce.charttime <= i.t0 GROUP BY 1),
spo2 AS (SELECT i.stay_id, min(ce.valuenum) AS spo2_min FROM inc i JOIN icu.chartevents ce ON ce.stay_id = i.stay_id
         WHERE ce.itemid = 320277 AND ce.valuenum BETWEEN 30 AND 100 AND ce.charttime >= i.intime AND ce.charttime <= i.t0 GROUP BY 1),
vent AS (SELECT DISTINCT i.stay_id FROM inc i JOIN icu.procedureevents pe ON pe.stay_id = i.stay_id
         WHERE pe.itemid IN (787541, 753461) AND pe.starttime >= i.intime AND pe.starttime <= i.t0),
vaso AS (SELECT DISTINCT i.stay_id FROM inc i JOIN hosp.emar m ON m.hadm_id = i.hadm_id
         WHERE m.medication ILIKE '%IV SOLN%' AND regexp_matches(upper(m.medication), 'NOREPINEPHRINE|PHENYLEPHRINE|DOPAMINE|EPINEPHRINE|VASOPRESSIN')
           AND m.charttime >= i.intime AND m.charttime <= i.t0),
inten AS (SELECT i.stay_id, count(DISTINCT l.itemid) AS n_items, count(DISTINCT l.charttime) AS n_draws
          FROM inc i JOIN hosp.labevents l ON l.subject_id = i.subject_id
          WHERE l.charttime >= i.intime AND l.charttime <= i.t0 AND (l.valuenum IS NOT NULL OR l.value IS NOT NULL) GROUP BY 1)""",
    "eicu": """
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.patientunitstayid),
demo AS (SELECT p.patientunitstayid, CASE WHEN p.gender = 'Female' THEN 'F' WHEN p.gender = 'Male' THEN 'M' END AS sex,
                TRY_CAST(IF(p.age = '> 89', '90', p.age) AS DOUBLE) AS age, p.apacheadmissiondx AS dxname,
                p.hospitaldischargelocation AS disch_loc
         FROM eicu.patient p WHERE p.patientunitstayid IN (SELECT patientunitstayid FROM inc)),
gcsm AS (SELECT n.patientunitstayid, min(TRY_CAST(n.nursingchartvalue AS DOUBLE)) AS gcs_motor FROM eicu.nursecharting n
         WHERE n.patientunitstayid IN (SELECT patientunitstayid FROM inc) AND n.nursingchartcelltypevallabel = 'Glasgow coma score'
           AND n.nursingchartcelltypevalname = 'Motor' AND n.nursingchartoffset BETWEEN 0 AND 1440 GROUP BY 1),
vent AS (SELECT DISTINCT t.patientunitstayid FROM eicu.treatment t WHERE t.patientunitstayid IN (SELECT patientunitstayid FROM inc)
         AND t.treatmentstring ILIKE '%mechanical ventilation%' AND t.treatmentstring NOT ILIKE '%non-invasive%'
         AND t.treatmentoffset BETWEEN 0 AND 1440),
vaso AS (SELECT DISTINCT d.patientunitstayid FROM eicu.infusiondrug d WHERE d.patientunitstayid IN (SELECT patientunitstayid FROM inc)
         AND regexp_matches(lower(d.drugname), 'norepinephrine|levophed|epinephrine|vasopressin|phenylephrine|neosynephrine|dopamine')
         AND d.infusionoffset BETWEEN 0 AND 1440 AND coalesce(TRY_CAST(d.drugrate AS DOUBLE), 1) > 0),
inten AS (SELECT l.patientunitstayid, count(DISTINCT l.labname) AS n_items, count(DISTINCT l.labresultoffset) AS n_draws
          FROM eicu.lab l WHERE l.patientunitstayid IN (SELECT patientunitstayid FROM inc) AND l.labresultoffset BETWEEN 0 AND 1440 GROUP BY 1),
pal AS (SELECT patientunitstayid, min(t) AS t FROM (
          SELECT g.patientunitstayid, g.cplitemoffset AS t FROM eicu.careplangeneral g
          WHERE g.cplgroup = 'Ordered Protocols' AND g.cplitemvalue = 'End of life' AND g.cplitemoffset > 1440
            AND g.patientunitstayid IN (SELECT patientunitstayid FROM inc)
          UNION ALL
          SELECT t.patientunitstayid, t.treatmentoffset FROM eicu.treatment t
          WHERE t.treatmentstring ILIKE '%palliative care consultation%' AND t.treatmentoffset > 1440
            AND t.patientunitstayid IN (SELECT patientunitstayid FROM inc)) GROUP BY 1)""",
    "aumc": """
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.admissionid),
abit AS (SELECT admissionid,
    max(CASE WHEN (itemid IN (13128, 13131) AND value IN ('Aneurysma Coiling bij SAB', 'Aneurysma chir. bij S.A.H.  ', 'Aneurysma chir. bij SAB', 'S.A.B.', 'Vaatspasme protocol'))
              OR (itemid IN (17004, 17014) AND value LIKE 'Subarachnoid hemorrhage%') THEN 1 ELSE 0 END) AS is_sah,
    max(CASE WHEN (itemid IN (13128, 13131) AND value = 'Intracerebraal haematoom') OR (itemid = 17004 AND value = 'Hemorrhage/hematoma, intracranial')
              OR (itemid = 17014 AND value = 'Hemorrhage/hematoma-intracranial, surgery for') THEN 1 ELSE 0 END) AS is_ich,
    max(CASE WHEN itemid = 13124 OR (itemid = 13130 AND value = 'Neurochirurgisch Trauma')
              OR (itemid IN (13128, 13131) AND value IN ('Epiduraal haematoom', 'Subduraal haematoom', 'Subduraal haematoom _OLD_1'))
              OR (itemid = 17004 AND value IN ('Hematoma, epidural', 'Hematoma, subdural')) OR (itemid = 17014 AND value LIKE 'Hematoma%')
              OR (itemid = 17007 AND value LIKE 'Head%') THEN 1 ELSE 0 END) AS is_tbi,
    max(CASE WHEN itemid = 17004 AND value = 'CVA, cerebrovascular accident/stroke' THEN 1 ELSE 0 END) AS is_isch,
    max(CASE WHEN (itemid = 13133 AND value = 'Na reanimatie') OR (itemid = 17004 AND value = 'Nontraumatic coma due to anoxia/ischemia')
              OR (itemid IN (16998, 17008) AND value LIKE 'Cardiac arrest (with or without respiratory arrest;%') THEN 1 ELSE 0 END) AS is_arrest
  FROM aumc.listitems WHERE admissionid IN (SELECT admissionid FROM inc)
    AND itemid IN (13124, 13128, 13130, 13131, 13133, 16998, 17004, 17007, 17008, 17014) GROUP BY 1),
gcsm AS (SELECT l.admissionid, min(7 - l.valueid) AS gcs_motor FROM aumc.listitems l JOIN inc i USING (admissionid)
         WHERE l.itemid = 6734 AND l.measuredat >= i.admittedat AND l.measuredat <= i.t0 GROUP BY 1),
vent AS (SELECT DISTINCT p.admissionid FROM aumc.processitems p JOIN inc i USING (admissionid)
         WHERE p.itemid = 9328 AND p.start <= i.t0 AND coalesce(p.stop, p.start) >= i.admittedat),
vaso AS (SELECT DISTINCT d.admissionid FROM aumc.drugitems d JOIN inc i USING (admissionid)
         WHERE d.itemid IN (7229, 6818, 7179, 19929, 9126) AND d.start <= i.t0 AND coalesce(d.stop, d.start) >= i.admittedat),
inten AS (SELECT n.admissionid, count(DISTINCT n.itemid) AS n_items, count(DISTINCT n.measuredat) AS n_draws
          FROM aumc.numericitems n JOIN inc i USING (admissionid)
          WHERE CAST(n.islabresult AS INTEGER) = 1 AND n.measuredat >= i.admittedat AND n.measuredat <= i.t0 GROUP BY 1)""",
    "sicdb": """
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.CaseID),
vent AS (SELECT DISTINCT r.CaseID FROM sicdb.data_range r JOIN inc i USING (CaseID)
         WHERE r.DataID IN (720, 3041) AND r.Offset <= i.t0 AND coalesce(r.OffsetEnd, r.Offset) >= coalesce(i.ICUOffset, 0)),
vaso AS (SELECT DISTINCT m.CaseID FROM sicdb.medication m JOIN inc i USING (CaseID)
         WHERE m.DrugID IN (1562, 1502, 1550, 1593, 1618) AND m.Offset <= i.t0 AND coalesce(m.OffsetDrugEnd, m.Offset) >= coalesce(i.ICUOffset, 0)),
inten AS (SELECT l.CaseID, count(DISTINCT l.LaboratoryID) AS n_items, count(DISTINCT l.Offset) AS n_draws
          FROM sicdb.laboratory l JOIN inc i USING (CaseID)
          WHERE l.Offset >= coalesce(i.ICUOffset, 0) AND l.Offset <= i.t0 GROUP BY 1)""",
    "jinhua": """
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.hadm_id),
demo AS (SELECT f.hadm_id, any_value(f.patient_gender_en) AS sex_raw FROM jinhua.medical_record_front_page f
         WHERE f.hadm_id IN (SELECT hadm_id FROM inc) GROUP BY 1),
vent AS (SELECT DISTINCT o.hadm_id FROM jinhua.orders o JOIN inc i USING (hadm_id)
         WHERE o.order_content IN ('呼吸机机械通气（有创）', '呼吸机机械通气', '呼吸机辅助呼吸')
           AND o.starttime_base <= i.t0 AND coalesce(o.endtime_base, o.starttime_base) >= i.icu_t),
vaso AS (SELECT DISTINCT m.hadm_id FROM jinhua.medication m JOIN inc i USING (hadm_id)
         WHERE regexp_matches(coalesce(m.atc_code, ''), 'C01CA03|C01CA24|C01CA04|C01CA06|C01CA09|H01BA01')
           AND m.dose_type_en IN ('Micropump injection', 'Micropump intravenous drip', 'Intravenous drip', 'Intravenous injection')
           AND m.starttime_base <= i.t0 AND coalesce(m.endtime_base, m.starttime_base) >= i.icu_t),
opr AS (SELECT DISTINCT s.hadm_id FROM jinhua.surgical_record_front_page s JOIN inc i USING (hadm_id)
        WHERE (s.surgical_code LIKE '01%' OR s.surgical_code LIKE '02%') AND s.surgery_endtime_base <= i.t0),
inten AS (SELECT l.hadm_id, count(DISTINCT l.inspection_name) AS n_items,
                 count(DISTINCT coalesce(l.test_specimen_time_base, l.report_time_base)) AS n_draws
          FROM jinhua.laboratory_test l JOIN inc i USING (hadm_id)
          WHERE coalesce(l.test_specimen_time_base, l.report_time_base) BETWEEN i.icu_t AND i.t0 GROUP BY 1),
tdls AS (SELECT DISTINCT e.subject_id AS hadm_id FROM ev e JOIN inc i ON i.hadm_id = e.subject_id
         WHERE e.termdc_t IS NOT NULL AND (
           EXISTS (SELECT 1 FROM jinhua.orders o WHERE o.hadm_id = i.hadm_id
                   AND (o.order_content IN ('呼吸机机械通气（有创）', '呼吸机机械通气', '呼吸机辅助呼吸') OR o.order_content LIKE '%病危%')
                   AND o.starttime_base <= e.termdc_t AND coalesce(o.endtime_base, e.termdc_t) >= e.termdc_t - 1440)
           OR EXISTS (SELECT 1 FROM jinhua.medication m WHERE m.hadm_id = i.hadm_id
                   AND regexp_matches(coalesce(m.atc_code, ''), 'C01CA03|C01CA24|C01CA04|C01CA06|C01CA09|H01BA01')
                   AND m.starttime_base <= e.termdc_t AND coalesce(m.endtime_base, e.termdc_t) >= e.termdc_t - 1440)))""",
    "zjpph": """
inc AS (SELECT b.* FROM base b JOIN expo x ON x.subject_id = b.hid),
demo AS (SELECT a.Hospital_ID_linked AS hid, any_value(a.Sex) AS sex_raw, any_value(a.Age_cut) AS age_cut
         FROM zjpph.admissions a WHERE a.Hospital_ID_linked IN (SELECT hid FROM inc) GROUP BY 1),
abit AS (SELECT Hospital_ID AS hid,
    max(CASE WHEN code LIKE 'I63%' THEN 1 ELSE 0 END) AS is_isch, max(CASE WHEN code LIKE 'I61%' THEN 1 ELSE 0 END) AS is_ich,
    max(CASE WHEN code LIKE 'I60%' THEN 1 ELSE 0 END) AS is_sah,
    max(CASE WHEN code LIKE 'S06%' AND code NOT LIKE 'S060%' THEN 1 ELSE 0 END) AS is_tbi,
    max(CASE WHEN code LIKE 'I46%' OR code LIKE 'G931%' THEN 1 ELSE 0 END) AS is_arrest
  FROM (SELECT Hospital_ID, upper(replace(coalesce(ICD10_code, ''), '.', '')) AS code FROM zjpph.diagnosis
        WHERE Hospital_ID IN (SELECT hid FROM inc)) GROUP BY 1),
vent AS (SELECT DISTINCT o.Hospital_ID AS hid FROM zjpph.medorder o JOIN inc i ON i.hid = o.Hospital_ID
         WHERE o.MedOrder_DESC LIKE '呼吸机辅助呼吸%' AND o.MedOrder_Start_DateTime <= i.t0
           AND coalesce(o.MedOrder_Stop_DateTime, o.MedOrder_Start_DateTime) >= i.icu_t),
vaso AS (SELECT DISTINCT m.Hospital_ID AS hid FROM zjpph.medication m JOIN inc i ON i.hid = m.Hospital_ID
         WHERE regexp_matches(lower(coalesce(m.Med_DESC_Eng, '')), 'norepinephrine|noradrenaline|epinephrine|adrenaline|dopamine|vasopressin|metaraminol|phenylephrine')
           AND m.Med_startTime <= i.t0 AND coalesce(m.Med_stopTime, m.Med_startTime) >= i.icu_t),
inten AS (SELECT l.Hospital_ID AS hid, count(DISTINCT l.Lab_itemName_Eng) AS n_items,
                 count(DISTINCT coalesce(l.LabSampleCollect_DateTime, l.Lab_DateTime)) AS n_draws
          FROM zjpph.lab l JOIN inc i ON i.hid = l.Hospital_ID
          WHERE coalesce(l.LabSampleCollect_DateTime, l.Lab_DateTime) BETWEEN i.icu_t AND i.t0 GROUP BY 1),
tdls AS (SELECT DISTINCT e.subject_id AS hid FROM ev e JOIN inc i ON i.hid = e.subject_id
         WHERE e.termdc_t IS NOT NULL AND (
           EXISTS (SELECT 1 FROM zjpph.medorder o WHERE o.Hospital_ID = i.hid
                   AND (o.MedOrder_DESC LIKE '呼吸机辅助呼吸%' OR o.MedOrder_DESC LIKE '%病危%')
                   AND o.MedOrder_Start_DateTime <= e.termdc_t AND coalesce(o.MedOrder_Stop_DateTime, e.termdc_t) >= e.termdc_t - 1)
           OR EXISTS (SELECT 1 FROM zjpph.medication m WHERE m.Hospital_ID = i.hid
                   AND regexp_matches(lower(coalesce(m.Med_DESC_Eng, '')), 'norepinephrine|noradrenaline|epinephrine|adrenaline|dopamine|vasopressin|metaraminol|phenylephrine')
                   AND m.Med_startTime <= e.termdc_t AND coalesce(m.Med_stopTime, e.termdc_t) >= e.termdc_t - 1)))""",
}

NULL_SEV = {"gcs": "CAST(NULL AS DOUBLE) AS gcs_motor", "sbp": "CAST(NULL AS DOUBLE) AS sbp_min",
            "spo2": "CAST(NULL AS DOUBLE) AS spo2_min", "aline": "CAST(NULL AS INTEGER) AS aline24",
            "op": "CAST(NULL AS INTEGER) AS op24", "ct": "CAST(NULL AS INTEGER) AS ct24"}

COHORT = {
    "mimiciv": f"""SELECT CAST(i.stay_id AS VARCHAR) AS pid, 'mimiciv' AS db, d.age, d.sex, a.is_isch, a.is_ich, a.is_sah, a.is_tbi,
  a.is_arrest, CAST(i.anchor_year_group AS VARCHAR) AS era, g.gcs_motor, {NULL_SEV['sbp']}, {NULL_SEV['spo2']}, {NULL_SEV['aline']},
  {NULL_SEV['op']}, {NULL_SEV['ct']}, CAST(v.stay_id IS NOT NULL AS INTEGER) AS vent24, CAST(z.stay_id IS NOT NULL AS INTEGER) AS vaso24,
  coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  date_diff('second', i.t0, e.death_ih_t) / 3600.0 AS h_death_ih, date_diff('second', i.t0, e.death_any_t) / 3600.0 AS h_death_any,
  date_diff('second', i.t0, e.wlst_t) / 3600.0 AS h_wlst, date_diff('second', i.t0, i.dischtime) / 3600.0 AS h_disch,
  i.discharge_location AS disch_loc, {COMMON_TAIL_NULLS},
  date_diff('second', i.t0, least(pc.t, pp.t)) / 3600.0 AS h_pal
FROM inc i JOIN demo d USING (stay_id) LEFT JOIN abit a USING (stay_id) LEFT JOIN gcsm g USING (stay_id)
LEFT JOIN vent v USING (stay_id) LEFT JOIN vaso z USING (stay_id) LEFT JOIN inten t USING (stay_id)
LEFT JOIN palc pc USING (stay_id) LEFT JOIN palp pp USING (stay_id)
LEFT JOIN ev e ON e.subject_id = i.stay_id""",
    "carevue": f"""SELECT CAST(i.stay_id AS VARCHAR) AS pid, 'carevue' AS db, least(d.age, 90) AS age, d.sex, a.is_isch, a.is_ich, a.is_sah,
  a.is_tbi, a.is_arrest, 'CareVue 2001-2008' AS era, g.gcs_motor, {NULL_SEV['sbp']}, {NULL_SEV['spo2']}, {NULL_SEV['aline']},
  {NULL_SEV['op']}, {NULL_SEV['ct']}, CAST(v.stay_id IS NOT NULL AS INTEGER) AS vent24, CAST(z.stay_id IS NOT NULL AS INTEGER) AS vaso24,
  coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  date_diff('second', i.t0, e.death_ih_t) / 3600.0 AS h_death_ih, date_diff('second', i.t0, e.death_any_t) / 3600.0 AS h_death_any,
  date_diff('second', i.t0, e.wlst_t) / 3600.0 AS h_wlst, date_diff('second', i.t0, i.dischtime) / 3600.0 AS h_disch,
  i.discharge_location AS disch_loc, {COMMON_TAIL_NULLS}, CAST(NULL AS DOUBLE) AS h_pal
FROM inc i JOIN demo d USING (stay_id) LEFT JOIN abit a USING (stay_id) LEFT JOIN gcsm g USING (stay_id)
LEFT JOIN vent v USING (stay_id) LEFT JOIN vaso z USING (stay_id) LEFT JOIN inten t USING (stay_id)
LEFT JOIN ev e ON e.subject_id = i.stay_id""",
    "nwicu": f"""SELECT CAST(i.stay_id AS VARCHAR) AS pid, 'nwicu' AS db, d.age, d.sex, a.is_isch, a.is_ich, a.is_sah, a.is_tbi,
  a.is_arrest, CAST(i.anchor_year_group AS VARCHAR) AS era, {NULL_SEV['gcs']}, s.sbp_min, o.spo2_min, {NULL_SEV['aline']},
  {NULL_SEV['op']}, {NULL_SEV['ct']}, CAST(v.stay_id IS NOT NULL AS INTEGER) AS vent24, CAST(z.stay_id IS NOT NULL AS INTEGER) AS vaso24,
  coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  date_diff('second', i.t0, e.death_t) / 3600.0 AS h_death_ih, CAST(NULL AS DOUBLE) AS h_death_any,
  date_diff('second', i.t0, e.wlst_t) / 3600.0 AS h_wlst, date_diff('second', i.t0, i.dischtime) / 3600.0 AS h_disch,
  i.discharge_location AS disch_loc, {COMMON_TAIL_NULLS}, CAST(NULL AS DOUBLE) AS h_pal
FROM inc i JOIN demo d USING (stay_id) LEFT JOIN abit a USING (stay_id) LEFT JOIN sbp s USING (stay_id) LEFT JOIN spo2 o USING (stay_id)
LEFT JOIN vent v USING (stay_id) LEFT JOIN vaso z USING (stay_id) LEFT JOIN inten t USING (stay_id)
LEFT JOIN ev e ON e.subject_id = i.stay_id""",
    "eicu": f"""SELECT CAST(i.patientunitstayid AS VARCHAR) AS pid, 'eicu' AS db, d.age, d.sex,
  CAST(d.dxname = 'CVA, cerebrovascular accident/stroke' AS INTEGER) AS is_isch,
  CAST(d.dxname IN ('Hemorrhage/hematoma, intracranial', 'Hemorrhage/hematoma-intracranial, surgery for') AS INTEGER) AS is_ich,
  CAST(d.dxname LIKE 'Subarachnoid hemorrhage%' AS INTEGER) AS is_sah,
  CAST(d.dxname LIKE 'Head%trauma' OR d.dxname LIKE 'Hematoma%' AS INTEGER) AS is_tbi,
  CAST(d.dxname LIKE 'Cardiac arrest%' OR d.dxname = 'Nontraumatic coma due to anoxia/ischemia' AS INTEGER) AS is_arrest,
  CAST(i.hospitaldischargeyear AS VARCHAR) AS era, g.gcs_motor, {NULL_SEV['sbp']}, {NULL_SEV['spo2']}, {NULL_SEV['aline']},
  {NULL_SEV['op']}, {NULL_SEV['ct']}, CAST(v.patientunitstayid IS NOT NULL AS INTEGER) AS vent24,
  CAST(z.patientunitstayid IS NOT NULL AS INTEGER) AS vaso24, coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  (e.death_t - i.t0) / 60.0 AS h_death_ih, CAST(NULL AS DOUBLE) AS h_death_any, (e.wlst_t - i.t0) / 60.0 AS h_wlst,
  (i.hospitaldischargeoffset - i.t0) / 60.0 AS h_disch, d.disch_loc, {COMMON_TAIL_NULLS}, (pl.t - i.t0) / 60.0 AS h_pal
FROM inc i JOIN demo d USING (patientunitstayid) LEFT JOIN gcsm g USING (patientunitstayid) LEFT JOIN vent v USING (patientunitstayid)
LEFT JOIN vaso z USING (patientunitstayid) LEFT JOIN inten t USING (patientunitstayid) LEFT JOIN pal pl USING (patientunitstayid)
LEFT JOIN ev e ON e.subject_id = i.patientunitstayid""",
    "aumc": f"""SELECT CAST(i.admissionid AS VARCHAR) AS pid, 'aumc' AS db, CAST(NULL AS DOUBLE) AS age, i.agegroup AS age_raw,
  i.gender AS sex_raw, a.is_isch, a.is_ich, a.is_sah, a.is_tbi, a.is_arrest, CAST(i.admissionyeargroup AS VARCHAR) AS era, g.gcs_motor,
  {NULL_SEV['sbp']}, {NULL_SEV['spo2']}, {NULL_SEV['aline']}, {NULL_SEV['op']}, {NULL_SEV['ct']},
  CAST(v.admissionid IS NOT NULL AS INTEGER) AS vent24, CAST(z.admissionid IS NOT NULL AS INTEGER) AS vaso24,
  coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  CAST(NULL AS DOUBLE) AS h_death_ih, (i.dateofdeath - i.t0) / 3600000.0 AS h_death_any, CAST(NULL AS DOUBLE) AS h_wlst,
  (i.dischargedat - i.t0) / 3600000.0 AS h_disch, i.destination AS disch_loc, {COMMON_TAIL_NULLS}, CAST(NULL AS DOUBLE) AS h_pal
FROM inc i LEFT JOIN abit a USING (admissionid) LEFT JOIN gcsm g USING (admissionid) LEFT JOIN vent v USING (admissionid)
LEFT JOIN vaso z USING (admissionid) LEFT JOIN inten t USING (admissionid)""",
    "sicdb": f"""SELECT CAST(i.CaseID AS VARCHAR) AS pid, 'sicdb' AS db, CAST(i.AgeOnAdmission AS DOUBLE) AS age, CAST(cs.Sex AS VARCHAR) AS sex_raw,
  CAST(i.icd LIKE 'I63%' AS INTEGER) AS is_isch, CAST(i.icd LIKE 'I61%' AS INTEGER) AS is_ich,
  CAST(i.icd LIKE 'I60%' AS INTEGER) AS is_sah,
  CAST((i.icd LIKE 'S06%' AND i.icd NOT LIKE 'S060%') OR coalesce(i.site, '') = 'Trauma: SHT' AS INTEGER) AS is_tbi,
  CAST(i.icd LIKE 'I46%' OR i.icd LIKE 'G931%' AS INTEGER) AS is_arrest,
  CAST(i.AdmissionYear AS VARCHAR) AS era, {NULL_SEV['gcs']}, {NULL_SEV['sbp']}, {NULL_SEV['spo2']},
  CAST(al.CaseID IS NOT NULL AS INTEGER) AS aline24, {NULL_SEV['op']}, {NULL_SEV['ct']},
  CAST(v.CaseID IS NOT NULL AS INTEGER) AS vent24, CAST(z.CaseID IS NOT NULL AS INTEGER) AS vaso24,
  coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  CAST(NULL AS DOUBLE) AS h_death_ih, (i.OffsetOfDeath - i.t0) / 3600.0 AS h_death_any, CAST(NULL AS DOUBLE) AS h_wlst,
  CAST(NULL AS DOUBLE) AS h_disch, CAST(cs.HospitalDischargeType AS VARCHAR) AS disch_loc, {COMMON_TAIL_NULLS}, CAST(NULL AS DOUBLE) AS h_pal
FROM inc i JOIN (SELECT CaseID AS cs_id, Sex, HospitalDischargeType FROM sicdb.cases) cs ON cs.cs_id = i.CaseID
LEFT JOIN (SELECT DISTINCT CaseID FROM aline) al USING (CaseID) LEFT JOIN vent v USING (CaseID)
LEFT JOIN vaso z USING (CaseID) LEFT JOIN inten t USING (CaseID)""",
    "jinhua": f"""SELECT CAST(i.hadm_id AS VARCHAR) AS pid, 'jinhua' AS db, CAST(i.age AS DOUBLE) AS age, d.sex_raw,
  CAST(i.main_icd LIKE 'I63%' AS INTEGER) AS is_isch, CAST(i.main_icd LIKE 'I61%' AS INTEGER) AS is_ich,
  CAST(i.main_icd LIKE 'I60%' AS INTEGER) AS is_sah, CAST(i.main_icd LIKE 'S06%' AS INTEGER) AS is_tbi, 0 AS is_arrest,
  CAST(i.anchor_year_group AS VARCHAR) AS era, {NULL_SEV['gcs']}, {NULL_SEV['sbp']}, {NULL_SEV['spo2']}, {NULL_SEV['aline']},
  CAST(op.hadm_id IS NOT NULL AS INTEGER) AS op24, CAST(c.hadm_id IS NOT NULL AS INTEGER) AS ct24,
  CAST(v.hadm_id IS NOT NULL AS INTEGER) AS vent24, CAST(z.hadm_id IS NOT NULL AS INTEGER) AS vaso24,
  coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  (e.death_t - i.t0) / 60.0 AS h_death_ih, CAST(NULL AS DOUBLE) AS h_death_any, CAST(NULL AS DOUBLE) AS h_wlst,
  (i.dischtime_base - i.t0) / 60.0 AS h_disch, i.discharge_type_en AS disch_loc, (e.termdc_t - i.t0) / 60.0 AS h_termdc,
  CAST(NULL AS INTEGER) AS notcured, CAST(ls.hadm_id IS NOT NULL AS INTEGER) AS td_lifesupport, CAST(NULL AS DOUBLE) AS h_pal
FROM inc i LEFT JOIN demo d USING (hadm_id) LEFT JOIN opr op USING (hadm_id) LEFT JOIN ct c USING (hadm_id)
LEFT JOIN vent v USING (hadm_id) LEFT JOIN vaso z USING (hadm_id) LEFT JOIN inten t USING (hadm_id) LEFT JOIN tdls ls USING (hadm_id)
LEFT JOIN ev e ON e.subject_id = i.hadm_id""",
    "zjpph": f"""SELECT CAST(i.hid AS VARCHAR) AS pid, 'zjpph' AS db, CAST(NULL AS DOUBLE) AS age, d.age_cut AS age_raw, d.sex_raw,
  a.is_isch, a.is_ich, a.is_sah, a.is_tbi, a.is_arrest, 'ZJPPH' AS era, {NULL_SEV['gcs']}, {NULL_SEV['sbp']}, {NULL_SEV['spo2']},
  {NULL_SEV['aline']}, {NULL_SEV['op']}, CAST(c.hid IS NOT NULL AS INTEGER) AS ct24,
  CAST(v.hid IS NOT NULL AS INTEGER) AS vent24, CAST(z.hid IS NOT NULL AS INTEGER) AS vaso24,
  coalesce(t.n_items, 0) AS n_items, coalesce(t.n_draws, 0) AS n_draws,
  (e.death_t - i.t0) * 24.0 AS h_death_ih, CAST(NULL AS DOUBLE) AS h_death_any, CAST(NULL AS DOUBLE) AS h_wlst,
  (i.Discharge_DateTime - i.t0) * 24.0 AS h_disch, i.StatusOnDischarge AS disch_loc, (e.termdc_t - i.t0) * 24.0 AS h_termdc,
  CAST(i.StatusOnDischarge = 'Not cured' AS INTEGER) AS notcured, CAST(ls.hid IS NOT NULL AS INTEGER) AS td_lifesupport, CAST(NULL AS DOUBLE) AS h_pal
FROM inc i LEFT JOIN demo d USING (hid) LEFT JOIN abit a USING (hid) LEFT JOIN ct c USING (hid)
LEFT JOIN vent v USING (hid) LEFT JOIN vaso z USING (hid) LEFT JOIN inten t USING (hid) LEFT JOIN tdls ls USING (hid)
LEFT JOIN ev e ON e.subject_id = i.hid""",
}

V2_NULLS = ("CAST(NULL AS VARCHAR) AS site, CAST(NULL AS DOUBLE) AS sev_score, CAST(NULL AS DOUBLE) AS h_extub, "
            "CAST(NULL AS INTEGER) AS reint, CAST(NULL AS DOUBLE) AS h_cmo, CAST(NULL AS DOUBLE) AS h_hospice")
V2_CTES = {
    "mimiciv": """
sofa1 AS (SELECT s.stay_id, max(s.sofa) AS sofa FROM derived.first_day_sofa s WHERE s.stay_id IN (SELECT stay_id FROM inc) GROUP BY 1),
ext1 AS (SELECT i.stay_id, min(pe.starttime) AS t FROM inc i JOIN icu.procedureevents pe ON pe.stay_id = i.stay_id
         WHERE pe.itemid = 227194 AND pe.starttime > i.t0 AND i.deathtime IS NOT NULL
           AND pe.starttime >= i.deathtime - INTERVAL 24 HOUR AND pe.starttime < i.deathtime GROUP BY 1),
reint1 AS (SELECT DISTINCT x.stay_id FROM ext1 x JOIN inc i ON i.stay_id = x.stay_id JOIN icu.procedureevents pe ON pe.stay_id = x.stay_id
           WHERE pe.itemid = 224385 AND pe.starttime > x.t AND pe.starttime < i.deathtime),
cmo1 AS (SELECT i.stay_id, min(c.charttime) AS t FROM inc i JOIN cmo c ON c.hadm_id = i.hadm_id WHERE c.charttime > i.t0 GROUP BY 1)""",
    "eicu": """
aps1 AS (SELECT a.patientunitstayid, max(CASE WHEN a.acutephysiologyscore >= 0 THEN a.acutephysiologyscore END) AS aps
         FROM eicu.apachepatientresult a WHERE a.apacheversion = 'IVa'
           AND a.patientunitstayid IN (SELECT patientunitstayid FROM inc) GROUP BY 1)""",
}
V2_SELECT = {
    "mimiciv": ("CAST(NULL AS VARCHAR) AS site, CAST(sf.sofa AS DOUBLE) AS sev_score, "
                "date_diff('second', i.t0, xt.t) / 3600.0 AS h_extub, CAST(ri.stay_id IS NOT NULL AS INTEGER) AS reint, "
                "date_diff('second', i.t0, c1.t) / 3600.0 AS h_cmo, "
                "CASE WHEN i.discharge_location ILIKE '%HOSPICE%' THEN date_diff('second', i.t0, i.dischtime) / 3600.0 END AS h_hospice"),
    "eicu": ("CAST(i.hospitalid AS VARCHAR) AS site, CAST(ap.aps AS DOUBLE) AS sev_score, CAST(NULL AS DOUBLE) AS h_extub, "
             "CAST(NULL AS INTEGER) AS reint, CAST(NULL AS DOUBLE) AS h_cmo, CAST(NULL AS DOUBLE) AS h_hospice"),
}
V2_JOIN = {
    "mimiciv": ("\nLEFT JOIN sofa1 sf USING (stay_id) LEFT JOIN ext1 xt USING (stay_id) LEFT JOIN reint1 ri USING (stay_id) "
                "LEFT JOIN cmo1 c1 USING (stay_id)"),
    "eicu": "\nLEFT JOIN aps1 ap USING (patientunitstayid)",
}

DX = {
    "mimiciv": "SELECT CAST(i.stay_id AS VARCHAR) AS pid, d.icd_code AS code, CAST(d.icd_version AS INTEGER) AS ver FROM inc i JOIN hosp.diagnoses_icd d ON d.hadm_id = i.hadm_id",
    "carevue": "SELECT CAST(i.stay_id AS VARCHAR) AS pid, d.icd9_code AS code, 9 AS ver FROM inc i JOIN hosp.diagnoses_icd d ON d.hadm_id = i.hadm_id",
    "nwicu": "SELECT CAST(i.stay_id AS VARCHAR) AS pid, d.icd_code AS code, CAST(d.icd_version AS INTEGER) AS ver FROM inc i JOIN hosp.diagnoses_icd d ON d.hadm_id = i.hadm_id",
    "eicu": "SELECT CAST(g.patientunitstayid AS VARCHAR) AS pid, g.icd9code AS code, 0 AS ver FROM eicu.diagnosis g WHERE g.patientunitstayid IN (SELECT patientunitstayid FROM inc)",
    "jinhua": "SELECT CAST(i.hadm_id AS VARCHAR) AS pid, g.diagnostic_code AS code, 10 AS ver FROM inc i JOIN jinhua.diagnosis g ON g.hadm_id = i.hadm_id",
    "zjpph": "SELECT CAST(i.hid AS VARCHAR) AS pid, g.ICD10_code AS code, 10 AS ver FROM inc i JOIN zjpph.diagnosis g ON g.Hospital_ID = i.hid",
}

MIMIC_PRE_ITEMS = {"hb": [51222], "wbc": [51301], "plt": [51265], "rdw": [51277], "mcv": [51250], "na": [50983],
                   "k": [50971], "cl": [50902], "hco3": [50882], "bun": [51006], "cr": [50912], "glu": [50931],
                   "ca": [50893], "mg": [50960], "phos": [50970], "tbil": [50885], "alt": [50861], "ast": [50878],
                   "alp": [50863], "inr": [51237], "ptt": [51275]}
_case = " ".join(f"WHEN l.itemid IN ({', '.join(map(str, v))}) THEN '{t}'" for t, v in MIMIC_PRE_ITEMS.items())
_ids = ", ".join(str(i) for v in MIMIC_PRE_ITEMS.values() for i in v)
PRE = {"mimiciv": f"""SELECT CAST(i.stay_id AS VARCHAR) AS pid, CASE {_case} END AS test, l.valuenum AS val, l.valueuom AS unit,
  date_diff('second', l.charttime, i.admittime) / 86400.0 AS days_before
FROM inc i JOIN hosp.labevents l ON l.subject_id = i.subject_id
WHERE l.itemid IN ({_ids}) AND l.valuenum IS NOT NULL
  AND l.charttime >= i.admittime - INTERVAL 365 DAY AND l.charttime <= i.admittime - INTERVAL 7 DAY"""}

EXTRA_LABS = {"nwicu": """SELECT CAST(b.stay_id AS VARCHAR) AS pid, 'pt' AS test, l.valuenum AS val, l.valueuom AS unit, l.flag AS flag,
  date_diff('second', b.intime, l.charttime) / 60.0 AS tmin, '100034' AS item, l.ref_range_lower AS ref_lo, l.ref_range_upper AS ref_hi
FROM inc b JOIN hosp.labevents l ON l.subject_id = b.subject_id
WHERE l.itemid = 100034 AND l.valuenum IS NOT NULL AND l.charttime >= b.intime AND l.charttime <= b.intime + INTERVAL 24 HOUR"""}


BASE_DB = {"jinhua_i62": "jinhua"}


def cohort_ctes(db):
    with open(os.path.join(SQL_DIR, COHORT_SQL[db]), encoding="utf-8") as f:
        text = "\n".join(l for l in f.read().splitlines() if not l.lstrip().startswith("--")).strip().rstrip(",")
    assert text.count("END AS test") == 1, db
    text = text.replace("END AS test", "END AS test, " + LAB_EXTRA[BASE_DB.get(db, db)], 1)
    for old, new in EDITS.get(db, []):
        assert text.count(old) == 1, (db, old)
        text = text.replace(old, new)
    n = len(re.findall(r"WHERE n\.n_tests >= 15", text))
    assert n == 1, (db, "expo threshold", n)
    return text.replace("WHERE n.n_tests >= 15", "WHERE n.n_tests >= 10")


def cohort_sql(b):
    c = COHORT[b]
    assert c.count("\nFROM inc i") == 1, b
    c = c.replace("\nFROM inc i", ",\n  " + V2_SELECT.get(b, V2_NULLS) + "\nFROM inc i", 1)
    return c + V2_JOIN.get(b, "")


def queries(db):
    b = BASE_DB.get(db, db)
    ctes = cohort_ctes(db) + ",\n" + EXTRA[b].strip() + (",\n" + V2_CTES[b].strip() if b in V2_CTES else "")
    idc = ID[db]
    q = {
        "cohort": f"WITH {ctes}\n" + cohort_sql(b).replace(f"'{b}' AS db", f"'{db}' AS db", 1),
        "labs": (f"WITH {ctes}\nSELECT CAST({idc} AS VARCHAR) AS pid, test, val, unit, flag, tmin, item, ref_lo, ref_hi FROM lab "
                 f"WHERE test IS NOT NULL AND {idc} IN (SELECT subject_id FROM expo)"),
    }
    if b in DX:
        q["dx"] = f"WITH {ctes}\n{DX[b]}"
    if db in PRE:
        q["pre"] = f"WITH {ctes}\n{PRE[db]}"
    if db in EXTRA_LABS:
        q["labs_extra"] = f"WITH {ctes}\n{EXTRA_LABS[db]}"
    return q


def run(db):
    os.makedirs(WORK, exist_ok=True)
    con = connect(PATHS[BASE_DB.get(db, db)], memory_limit="4GB", threads=4)
    try:
        for name, sql in queries(db).items():
            t = time.time()
            target = os.path.join(WORK, f"{db}_{name}.parquet").replace("\\", "/")
            con.execute(f"COPY ({sql}) TO '{target}' (FORMAT PARQUET)")
            n = con.execute(f"SELECT count(*) FROM read_parquet('{target}')").fetchone()[0]
            print(f"{db} | {name} | written | rows {n} | {time.time() - t:.0f}s")
    finally:
        con.close()


def carevue_extract():
    out = os.path.join(WORK, "carevue_extract")
    con = connect(CAREVUE_PARQUET, memory_limit="1GB", threads=2)
    lab_ids = ",".join(str(r[0]) for r in con.execute("SELECT itemid FROM hosp.d_labitems ORDER BY 1").fetchall())
    con.close()
    cmd = [sys.executable, "-X", "utf8", os.path.join(CODE_DIR, "tools", "helpers", "extract_mimic3_carevue.py"),
           "--src", CAREVUE_SRC, "--out", out, "--chart-items", "454,128,720,467,683", "--lab-items", lab_ids,
           "--input-items", "30047,30120,30044,30119,30309,30051,30127,30128,30043,30307"]
    print("carevue | extractor | exit", subprocess.run(cmd).returncode)
    import duckdb
    c = duckdb.connect()
    src = os.path.join(CAREVUE_SRC, "DIAGNOSES_ICD.csv.gz").replace("\\", "/")
    dst = os.path.join(out, "hosp", "diagnoses_icd.parquet").replace("\\", "/")
    c.execute(f"COPY (SELECT TRY_CAST(SUBJECT_ID AS BIGINT) AS subject_id, TRY_CAST(HADM_ID AS BIGINT) AS hadm_id, "
              f"TRY_CAST(SEQ_NUM AS INTEGER) AS seq_num, ICD9_CODE AS icd9_code, ICD9_CODE AS icd_code, 9 AS icd_version "
              f"FROM read_csv('{src}', all_varchar = true)) TO '{dst}' (FORMAT PARQUET)")
    print("carevue | diagnoses_icd | written")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "carevue-extract":
        carevue_extract()
    elif cmd == "run":
        for d in (list(COHORT_SQL) if sys.argv[2] == "all" else [sys.argv[2]]):
            run(d)
