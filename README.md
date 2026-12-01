# FILAB-ABI

Code for "Laboratory frailty index versus its component tests for prognosis after acute brain injury: a cohort study
in eight intensive care databases". It extracts the cohorts from eight intensive care databases,
builds the laboratory frailty index (FI-Lab) from 21 first-day blood tests, and compares models with and without the
index (out-of-sample ΔAUC) when it is added to clinical variables, to a severity score and to its own tests.

## Data

MIMIC-IV 3.1, eICU-CRD 2.0, the CareVue subset of MIMIC-III 1.4, NWICU 0.1.0 and SICdb 1.0.8 are available to
credentialed researchers through PhysioNet, AmsterdamUMCdb 1.0.2 through Amsterdam UMC, and JinhuaNSICU 1.2 and ZJPPH 3
through the OMIX archive of the China National Center for Bioinformation.

## Setup

Python 3.13 with the packages in `environment/requirements.txt`; the conversion scripts also need
`environment/requirements-conversion.txt`. The code uses `data/` (the databases as Parquet files), `work/`
(patient-level tables) and `results/` under the repository root; `FILAB_DATA_DIR`, `FILAB_WORK_DIR` and
`FILAB_RESULTS_DIR` point to other folders.

Each download is converted to Parquet once, from the repository root (`<folder>` is the download):

| Database | Command | Output |
|---|---|---|
| MIMIC-IV | `python code/tools/helpers/convert_mimic_parquet.py --src <folder> --out data/mimiciv` | `data/mimiciv/hosp/`, `data/mimiciv/icu/` |
| MIMIC-IV derived tables | `python code/tools/helpers/build_mimic_derived.py --parquet-dir data/mimiciv` | `data/mimiciv/derived/` |
| eICU-CRD | `python code/tools/helpers/convert_mimic_parquet.py --dataset eicu --src <folder> --out data/eicu` | `data/eicu/eicu/` |
| CareVue | copy the CSV files to `data/carevue/`, then `python code/extract.py carevue-extract` | `data/carevue/parquet/` |
| AmsterdamUMCdb | `python code/tools/helpers/convert_aumc_parquet.py --src <folder> --out data/aumc` | `data/aumc/aumc/` |
| NWICU | `python code/tools/helpers/convert_nwicu_parquet.py --src <folder> --out data/nwicu` | `data/nwicu/hosp/`, `data/nwicu/icu/` |
| SICdb | `python code/tools/helpers/convert_sicdb_parquet.py --src <folder> --out data/sicdb` | `data/sicdb/sicdb/` |
| JinhuaNSICU | `python code/tools/helpers/convert_jinhua_parquet.py --src <folder> --out data/jinhua` | `data/jinhua/jinhua/` |
| ZJPPH | `python code/tools/helpers/convert_zjpph_parquet.py --src <folder> --out data/zjpph` | `data/zjpph/zjpph/` |

For MIMIC-IV, `<folder>` holds the extracted `mimic-iv-3.1` download. An interrupted conversion continues where it
stopped when the same command is run again. The ZJPPH download gives the long hospital identifiers of PtAdmiTable.csv and
ExamReport.csv in rounded form (for example 3.37E+11), so the ZJPPH script also writes `zjpph.admissions` and
`zjpph.examreport_linked`, in which each row carries the full identifier of its admission (`Hospital_ID_linked`) and how
it was matched (`admission_link`: exact, only_admission, digits or stay; empty where it stays ambiguous).

## Running the analysis

```
python code/extract.py run all
python code/build.py all
python code/analyses.py cohorts
python code/analyses.py primary
python code/analyses.py secondary
python code/analyses.py benchmark
python code/figure_values.py flow
python code/figure_values.py detail
python code/reference_tables.py a
python code/reference_tables.py b
```

## Code

| File | Contents |
|---|---|
| `sql/` | cohort query of each database; `cohort_jinhua_i62.sql` also admits ICD-10 I62 (a sensitivity analysis) |
| `extract.py` | runs the cohort queries and writes the patient-level tables |
| `build.py` | analysis tables: unit conversion, plausibility limits, deficits, the FI-Lab and its variants, outcomes, Charlson score, prior-encounter index |
| `models.py` | nested spline models, logistic regression and gradient boosting with repeated cross-validation, ΔAUC with bootstrap intervals, calibration, imputation, random-effects pooling |
| `analyses.py` | cohorts, the primary analysis, and the secondary, sensitivity and exploratory analyses |
| `benchmark.py` | counts of a published MIMIC-IV cohort, reproduced as described in the Methods |
| `figure_values.py` | numbers behind the figures: flow of participants, calibration, decision-curve reference, hospital-group folds |
| `reference_tables.py` | reference ranges for deficits (Table S2) and the units recorded in each database |
| `common.py` | tests, databases, reference and plausibility limits, unit factors, Charlson codes, rounding of counts |
| `tools/helpers/` | conversion scripts and helpers; `vendor/` holds the files of MIT-LCP's mimic-code and eicu-code that they read (MIT; see `SOURCE.txt`) |

## Tables and figures

| Table or figure | Script |
|---|---|
| Table 1, Figure 1 | `analyses.py` (`cohorts`, `primary`) |
| Table 2, Figure 2 | `analyses.py` (`primary`, `secondary`) |
| Table 3 | `analyses.py` (`secondary`) |
| Table 4, Figure 4 | `analyses.py` (`secondary`), `figure_values.py detail` |
| Figure 3, Table S5 | `analyses.py` (`secondary`) |
| Table S1 | `sql/`, `extract.py`, `models.py` |
| Table S2 | `reference_tables.py a`, `common.py` |
| Table S3 | `analyses.py` (`cohorts`) |
| Tables S4, S6 and S8 to S13 | `analyses.py` (`secondary`) |
| Tables S7 and S14 | `analyses.py` (`primary`, `secondary`) |
| Figure S1 | `figure_values.py` (`flow`, `detail`), `extract.py` |
| Figures S2 and S3 | `figure_values.py detail`, `analyses.py` (`secondary`) |

Counts in the results files are rounded to the nearest 5, as in the article. The four-decimal Hartung–Knapp–Sidik–Jonkman
interval in Table 2 and Table S14 is `models.reml_pool` applied to `results/primary_estimates.json`, and the calibration
agreement reported in Additional file 1 compares `figure_detail.txt` with `secondary.txt`.

## Licence

The code is released under the MIT License (see `LICENSE`).
