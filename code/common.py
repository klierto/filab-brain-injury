import math
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("FILAB_DATA_DIR", os.path.join(ROOT, "data"))
WORK = os.environ.get("FILAB_WORK_DIR", os.path.join(ROOT, "work"))
RESULTS = os.environ.get("FILAB_RESULTS_DIR", os.path.join(ROOT, "results"))
SPEC = RESULTS
SQL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sql")
CODE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(CODE_DIR, "tools", "helpers"))

T21 = ["hb", "wbc", "plt", "rdw", "mcv", "na", "k", "cl", "hco3", "bun", "cr", "glu", "ca", "mg", "phos", "tbil", "alt",
       "ast", "alp", "inr", "ptt"]
EXTRA4 = ["alb", "crp", "lymph", "neut"]
T25 = T21 + EXTRA4
LIVER = ["tbil", "alt", "ast", "alp"]
T17 = [t for t in T21 if t not in LIVER]

DBS = ["mimiciv", "eicu", "carevue", "aumc", "nwicu", "sicdb", "jinhua", "zjpph"]
POOLED = ["mimiciv", "eicu", "carevue"]
CHINESE_PAIR = ["jinhua", "zjpph"]
US_SPLIT = ["mimiciv", "eicu", "carevue"]
ABSENT = {"nwicu": ["inr"], "aumc": ["rdw"], "zjpph": ["na", "k", "cl", "mg"], "sicdb": ["rdw"]}
SEED = 20261127

REF = {
    "hb": {"F": (11.2, 15.7), "M": (13.7, 17.5)}, "wbc": (4.0, 10.0), "plt": (150.0, 400.0), "rdw": (10.5, 15.5),
    "mcv": (82.0, 98.0), "na": (133.0, 145.0), "k": (3.3, 5.1), "cl": (96.0, 108.0), "hco3": (22.0, 32.0),
    "bun": (6.0, 20.0), "cr": {"F": (0.4, 1.1), "M": (0.5, 1.2)}, "glu": (70.0, 100.0), "ca": (8.4, 10.3),
    "mg": (1.6, 2.6), "phos": (2.7, 4.5), "tbil": (0.0, 1.5), "alt": (0.0, 40.0), "ast": (0.0, 40.0),
    "alp": {"F": (35.0, 105.0), "M": (40.0, 130.0)}, "inr": (0.9, 1.1), "ptt": (25.0, 36.5),
    "alb": (3.5, 5.2), "crp": (0.0, 5.0),
    "lymph": {"pct": (19.0, 53.0), "abs": (1.2, 3.7)}, "neut": {"pct": (34.0, 71.0), "abs": (1.6, 6.1)},
}

LIMITS = {"hb": (2, 25), "wbc": (0.05, 500), "plt": (1, 2000), "rdw": (5, 50), "mcv": (40, 150), "na": (100, 200),
          "k": (1, 12), "cl": (50, 160), "hco3": (2, 60), "bun": (1, 300), "cr": (0.1, 30), "glu": (10, 2000),
          "ca": (2, 20), "mg": (0.2, 10), "phos": (0.2, 30), "tbil": (0.05, 80), "alt": (1, 20000), "ast": (1, 20000),
          "alp": (5, 5000), "inr": (0.5, 20), "ptt": (10, 250), "alb": (0.5, 7), "crp": (0, 1000), "lymph": (0, 500),
          "neut": (0, 500)}

SI = {"hb": 0.1, "cr": 1 / 88.42, "bun": 2.801, "glu": 18.016, "ca": 4.008, "mg": 2.431, "phos": 3.097,
      "tbil": 1 / 17.104, "alb": 0.1}
FACTOR = {
    "mimiciv": {}, "eicu": {}, "carevue": {}, "nwicu": {},
    "aumc": dict(SI, hb=1.611),
    "jinhua": dict(SI), "zjpph": dict(SI),
    "sicdb": {"bun": 0.4667, "ca": 4.008, "mg": 2.431, "phos": 3.097,
              "crp": 10.0},
}
ZJPPH_TCO2_ML_DL = r"^Total carbon dioxide \| (Arterial blood|Whole Blood)( \| sb=.*)?$"
ML_PER_MMOL_CO2 = 2.226
ZJPPH_TCO2_RATIO = 1.6
ZJPPH_TCO2_VALUE = 35.0
SICDB_INR_FLOOR = 1.2

CHARLSON10 = {
    "mi": ["I21", "I22", "I252"],
    "chf": ["I099", "I110", "I130", "I132", "I255", "I420", "I425", "I426", "I427", "I428", "I429", "I43", "I50", "P290"],
    "pvd": ["I70", "I71", "I731", "I738", "I739", "I771", "I790", "I792", "K551", "K558", "K559", "Z958", "Z959"],
    "cvd": ["G45", "G46", "H340", "I6"],
    "dementia": ["F00", "F01", "F02", "F03", "F051", "G30", "G311"],
    "copd": ["I278", "I279", "J40", "J41", "J42", "J43", "J44", "J45", "J46", "J47", "J60", "J61", "J62", "J63", "J64",
             "J65", "J66", "J67", "J684", "J701", "J703"],
    "rheum": ["M05", "M06", "M315", "M32", "M33", "M34", "M351", "M353", "M360"],
    "pud": ["K25", "K26", "K27", "K28"],
    "mildliver": ["B18", "K700", "K701", "K702", "K703", "K709", "K713", "K714", "K715", "K717", "K73", "K74", "K760",
                  "K762", "K763", "K764", "K768", "K769", "Z944"],
    "dm": ["E100", "E101", "E106", "E108", "E109", "E110", "E111", "E116", "E118", "E119", "E120", "E121", "E126",
           "E128", "E129", "E130", "E131", "E136", "E138", "E139", "E140", "E141", "E146", "E148", "E149"],
    "dmcx": ["E102", "E103", "E104", "E105", "E107", "E112", "E113", "E114", "E115", "E117", "E122", "E123", "E124",
             "E125", "E127", "E132", "E133", "E134", "E135", "E137", "E142", "E143", "E144", "E145", "E147"],
    "hemi": ["G041", "G114", "G801", "G802", "G81", "G82", "G830", "G831", "G832", "G833", "G834", "G839"],
    "renal": ["I120", "I131", "N032", "N033", "N034", "N035", "N036", "N037", "N052", "N053", "N054", "N055", "N056",
              "N057", "N18", "N19", "N250", "Z490", "Z491", "Z492", "Z940", "Z992"],
    "cancer": ["C" + f"{i:02d}" for i in list(range(0, 27)) + list(range(30, 35)) + list(range(37, 42)) + [43]
               + list(range(45, 59)) + list(range(60, 77)) + list(range(81, 86)) + [88] + list(range(90, 98))],
    "sevliver": ["I850", "I859", "I864", "I982", "K704", "K711", "K721", "K729", "K765", "K766", "K767"],
    "mets": ["C77", "C78", "C79", "C80"],
    "hiv": ["B20", "B21", "B22", "B24"],
}
CHARLSON9 = {
    "mi": ["410", "412"],
    "chf": ["39891", "40201", "40211", "40291", "40401", "40403", "40411", "40413", "40491", "40493", "4254", "4255",
            "4256", "4257", "4258", "4259", "428"],
    "pvd": ["0930", "4373", "440", "441", "4431", "4432", "4433", "4434", "4435", "4436", "4437", "4438", "4439", "4471",
            "5571", "5579", "V434"],
    "cvd": ["36234", "430", "431", "432", "433", "434", "435", "436", "437", "438"],
    "dementia": ["290", "2941", "3312"],
    "copd": ["4168", "4169"] + [str(i) for i in range(490, 506)] + ["5064", "5081", "5088"],
    "rheum": ["4465", "7100", "7101", "7102", "7103", "7104", "7140", "7141", "7142", "7148", "725"],
    "pud": ["531", "532", "533", "534"],
    "mildliver": ["07022", "07023", "07032", "07033", "07044", "07054", "0706", "0709", "570", "571", "5733", "5734",
                  "5738", "5739", "V427"],
    "dm": ["2500", "2501", "2502", "2503", "2508", "2509"],
    "dmcx": ["2504", "2505", "2506", "2507"],
    "hemi": ["3341", "342", "343", "3440", "3441", "3442", "3443", "3444", "3445", "3446", "3449"],
    "renal": ["40301", "40311", "40391", "40402", "40403", "40412", "40413", "40492", "40493", "582", "5830", "5831",
              "5832", "5833", "5834", "5835", "5836", "5837", "585", "586", "5880", "V420", "V451", "V56"],
    "cancer": [str(i) for i in range(140, 173)] + [str(i) for i in range(174, 195)] + ["1950", "1951", "1952", "1953",
               "1954", "1955", "1958"] + [str(i) for i in range(200, 209)] + ["2386"],
    "sevliver": ["4560", "4561", "4562", "5722", "5723", "5724", "5725", "5726", "5727", "5728"],
    "mets": ["196", "197", "198", "199"],
    "hiv": ["042", "043", "044"],
}
CHRONIC = [c for c in CHARLSON10 if c not in ("cvd", "hemi")]

CHARLSON_W = {"mi": 1, "chf": 1, "pvd": 1, "cvd": 1, "dementia": 1, "copd": 1, "rheum": 1, "pud": 1, "mildliver": 1,
              "dm": 1, "dmcx": 2, "hemi": 2, "renal": 2, "cancer": 2, "sevliver": 3, "mets": 6, "hiv": 6}

SYSTEMS = {"haematology": ["hb", "wbc", "plt", "rdw", "mcv"],
           "electrolytes": ["na", "k", "cl", "hco3", "ca", "mg", "phos"],
           "renal": ["bun", "cr"], "liver": ["tbil", "alt", "ast", "alp"], "coagulation": ["inr", "ptt"],
           "glucose": ["glu"]}
assert sorted(t for v in SYSTEMS.values() for t in v) == sorted(T21)


def charlson_flags(codes):
    found = set()
    for code, ver in codes:
        c = re.sub(r"[^0-9A-Z]", "", str(code).upper())
        if not c:
            continue
        table = CHARLSON9 if int(ver) == 9 else CHARLSON10
        for cond, prefixes in table.items():
            if any(c.startswith(p) for p in prefixes):
                found.add(cond)
    return found


def charlson_score(flags, drop=("cvd", "hemi")):
    f = set(flags) - set(drop)
    if "dmcx" in f:
        f.discard("dm")
    if "sevliver" in f:
        f.discard("mildliver")
    if "mets" in f:
        f.discard("cancer")
    return sum(CHARLSON_W[c] for c in f)


def mask(n):
    if n is None or (isinstance(n, float) and math.isnan(n)):
        return "NA"
    n = int(round(n))
    if n <= 0:
        return "0"
    if n < 10:
        return "<10"
    return str(5 * math.floor(n / 5 + 0.5))


def pct(k, n):
    if not n or k is None or k < 10:
        return "masked" if k else "0"
    return f"{100.0 * k / n:.1f}"


def write_lines(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))

