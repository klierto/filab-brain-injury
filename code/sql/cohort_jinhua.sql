adm AS (
  SELECT f.subject_id AS patient, f.hadm_id, f.age, f.anchor_year_group, f.discharge_type_en, f.dischtime_base,
    TRY_CAST(f.admitted_rank AS INTEGER) AS adm_rank,
    upper(replace(coalesce(f.discharge_diagnosis_code, ''), '.', '')) AS main_icd
  FROM jinhua.medical_record_front_page f
),
abi AS (
  SELECT a.*, row_number() OVER (PARTITION BY a.patient ORDER BY a.adm_rank, a.hadm_id) AS rn
  FROM adm a
  WHERE a.age >= 18
    AND (regexp_matches(a.main_icd, '^I6[013]') OR (a.main_icd LIKE 'S06%' AND a.main_icd NOT LIKE 'S060%'))
),
cand AS (
  SELECT * FROM abi WHERE rn = 1
),
icu_start AS (
  SELECT hadm_id, min(t) AS icu_t FROM (
    SELECT o.hadm_id, o.starttime_base AS t FROM jinhua.orders o
    WHERE o.order_content = '特级护理' AND o.hadm_id IN (SELECT hadm_id FROM cand)
    UNION ALL
    SELECT tr.hadm_id, tr.intime_base FROM jinhua.transfer tr
    WHERE tr.transfer_department IN ('重症监护住院部', '急诊重症监护住院部') AND tr.hadm_id IN (SELECT hadm_id FROM cand)
  ) GROUP BY hadm_id
),
autodc AS (
  SELECT o.hadm_id, min(o.starttime_base) AS t FROM jinhua.orders o
  WHERE o.order_content = '自动出院' AND o.hadm_id IN (SELECT hadm_id FROM cand)
  GROUP BY o.hadm_id
),
base AS (
  SELECT c.*, s.icu_t, s.icu_t + 1440 AS t0, d.t AS autodc_t
  FROM cand c JOIN icu_start s USING (hadm_id) LEFT JOIN autodc d USING (hadm_id)
  WHERE s.icu_t <= 1440
    AND c.dischtime_base > s.icu_t + 1440
    AND (d.t IS NULL OR d.t > s.icu_t + 1440)
),
lab AS (
  SELECT b.hadm_id,
    CASE WHEN l.inspection_name IN ('血红蛋白', '血红蛋白浓度') THEN 'hb'
         WHEN l.inspection_name IN ('白细胞', '白细胞总数') THEN 'wbc'
         WHEN l.inspection_name IN ('血小板', '血小板总数') THEN 'plt'
         WHEN l.inspection_name = '红细胞分布宽度' THEN 'rdw'
         WHEN l.inspection_name = '平均红细胞体积' THEN 'mcv'
         WHEN l.inspection_name IN ('淋巴细胞', '淋巴细胞数', '淋巴细胞百分比') THEN 'lymph'
         WHEN l.inspection_name IN ('嗜中性粒细胞', '嗜中性粒细胞数', '嗜中性粒细胞百分比') THEN 'neut'
         WHEN l.inspection_name IN ('钠', '钠[干化学]') THEN 'na'
         WHEN l.inspection_name IN ('钾', '钾[干化学]') THEN 'k'
         WHEN l.inspection_name IN ('氯', '氯[干化学]') THEN 'cl'
         WHEN l.inspection_name IN ('二氧化碳总量', '实际碳酸氢根') THEN 'hco3'
         WHEN l.inspection_name IN ('尿素', '尿素[干化学]', '尿素氮', '尿素氮(尿素)') THEN 'bun'
         WHEN l.inspection_name IN ('肌酐', '肌酐[干化学]') THEN 'cr'
         WHEN l.inspection_name IN ('葡萄糖', '葡萄糖[干化学]') THEN 'glu'
         WHEN l.inspection_name IN ('钙', '钙[干化学]') THEN 'ca'
         WHEN l.inspection_name IN ('镁', '镁[干化学]') THEN 'mg'
         WHEN l.inspection_name = '磷' THEN 'phos'
         WHEN l.inspection_name IN ('白蛋白', '白蛋白[干化学]') THEN 'alb'
         WHEN l.inspection_name IN ('总胆红素', '总胆红素[干化学]') THEN 'tbil'
         WHEN l.inspection_name IN ('谷丙转氨酶', '谷丙转氨酶[干化学]') THEN 'alt'
         WHEN l.inspection_name IN ('谷草转氨酶', '谷草转氨酶[干化学]') THEN 'ast'
         WHEN l.inspection_name = '碱性磷酸酶' THEN 'alp'
         WHEN l.inspection_name IN ('INR', '国际标准化比值', '国际标准化比值(INR)') THEN 'inr'
         WHEN l.inspection_name IN ('APTT', '活化部分凝血活酶时间', '活化部分凝血活酶时间(APTT)') THEN 'ptt'
         WHEN l.inspection_name IN ('C反应蛋白', 'C反应蛋白(CRP)', '超敏CRP', '超敏CRP.', '超敏C反应蛋白', '超敏C反应蛋白*') THEN 'crp'
    END AS test
  FROM base b JOIN jinhua.laboratory_test l ON l.hadm_id = b.hadm_id
  WHERE TRY_CAST(l.test_results_quantitative AS DOUBLE) IS NOT NULL
    AND coalesce(l.test_specimen_time_base, l.report_time_base) >= b.icu_t
    AND coalesce(l.test_specimen_time_base, l.report_time_base) <= b.icu_t + 1440
),
labn AS (
  SELECT hadm_id, count(DISTINCT CASE WHEN test IN ('hb', 'wbc', 'plt', 'rdw', 'mcv', 'na', 'k', 'cl', 'hco3', 'bun', 'cr', 'glu', 'ca', 'mg', 'phos', 'tbil', 'alt', 'ast', 'alp', 'inr', 'ptt') THEN test END) AS n_tests FROM lab WHERE test IS NOT NULL GROUP BY 1
),
elig AS (
  SELECT hadm_id AS subject_id, anchor_year_group AS era FROM base
),
expo AS (
  SELECT b.hadm_id AS subject_id, CAST(b.t0 AS DOUBLE) AS t0, CAST(NULL AS VARCHAR) AS arm
  FROM base b JOIN labn n USING (hadm_id)
  WHERE n.n_tests >= 15
),
ev AS (
  SELECT x.subject_id, x.t0,
    CASE WHEN b.discharge_type_en = 'Die' THEN b.dischtime_base END AS death_t,
    least(CASE WHEN b.discharge_type_en = 'Leaving the hospital without medical advice' THEN b.dischtime_base END,
          b.autodc_t) AS termdc_t
  FROM expo x JOIN base b ON b.hadm_id = x.subject_id
),
outc AS (
  SELECT subject_id, 'death_no_termdc_30d' AS outcome, (death_t - t0) / 60.0 AS event_h
  FROM ev
  WHERE death_t IS NOT NULL AND death_t <= t0 + 43200 AND (termdc_t IS NULL OR termdc_t > death_t)
  UNION ALL
  SELECT subject_id, 'termdc_30d', (termdc_t - t0) / 60.0
  FROM ev
  WHERE termdc_t IS NOT NULL AND termdc_t <= t0 + 43200 AND (death_t IS NULL OR death_t >= termdc_t)
  UNION ALL
  SELECT subject_id, 'death_or_termdc_30d', (least(coalesce(death_t, termdc_t), coalesce(termdc_t, death_t)) - t0) / 60.0
  FROM ev
  WHERE least(coalesce(death_t, termdc_t), coalesce(termdc_t, death_t)) <= t0 + 43200
),
ct AS (
  SELECT DISTINCT b.hadm_id
  FROM base b JOIN jinhua.examination e ON e.hadm_id = b.hadm_id
  WHERE e.check_type_en = 'CT'
    AND coalesce(e.check_time_base, e.examine_time_base) BETWEEN b.icu_t AND b.icu_t + 1440
),
tests AS (
  SELECT * FROM (VALUES ('hb'), ('wbc'), ('plt'), ('rdw'), ('mcv'), ('na'), ('k'), ('cl'), ('hco3'), ('bun'),
    ('cr'), ('glu'), ('ca'), ('mg'), ('phos'), ('tbil'), ('alt'), ('ast'), ('alp'), ('inr'), ('ptt')) AS t(test)
),
labset AS (
  SELECT DISTINCT hadm_id, test FROM lab WHERE test IS NOT NULL
),
conf AS (
  SELECT x.subject_id, 'ct_24h' AS item, c.hadm_id IS NOT NULL AS available
  FROM expo x LEFT JOIN ct c ON c.hadm_id = x.subject_id
  UNION ALL
  SELECT x.subject_id, 'test_' || t.test, s.hadm_id IS NOT NULL
  FROM expo x CROSS JOIN tests t
  LEFT JOIN labset s ON s.hadm_id = x.subject_id AND s.test = t.test
)
