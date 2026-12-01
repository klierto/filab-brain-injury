import os
import re
import sys
import warnings

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import models as M
import analyses as S
from common import DBS, RESULTS, SEED, mask, pct, write_lines
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedGroupKFold

warnings.filterwarnings("ignore")

_US = ["ICU admission within 24 h of hospital admission", "still in the ICU 24 h after ICU admission",
       "alive 24 h after ICU admission (hospital death time)", "alive 24 h after ICU admission (date of death)",
       "no comfort-measures order by 24 h"]
FLOW_LABELS = {
    "mimiciv": _US, "carevue": _US,
    "eicu": ["ICU admission within 24 h of hospital admission", "still in the ICU 24 h after ICU admission",
             "not dead in hospital by 24 h", "no comfort-measures care plan by 24 h"],
    "aumc": ["still in the ICU 24 h after ICU admission", "alive 24 h after ICU admission",
             "no treatment-limitation record by 24 h"],
    "nwicu": ["ICU admission within 24 h of hospital admission", "still in the ICU 24 h after ICU admission",
              "alive 24 h after ICU admission", "no hospice marker by 24 h"],
    "sicdb": ["first stay, aged 18 or older", "still in the ICU 24 h after ICU admission", "alive 24 h after ICU admission"],
    "jinhua": ["ICU-level care within 24 h of admission", "in hospital 24 h after ICU-level care starts",
               "no discharge against advice by 24 h"],
    "zjpph": ["in hospital 24 h after ICU-level care starts", "no discharge against advice by 24 h"],
}
CAND = {db: "candidates: each patient's first eligible stay or admission with acute brain injury, as the cohort query defines it"
        for db in DBS}
CAND["sicdb"] = "candidates: ICU stays with acute brain injury, as the cohort query defines it"
JOIN = "with ICU-level care (the cohort query's start of ICU-level care)"
THRESHOLDS = np.arange(0.10, 0.51, 0.05)
N_BAND = 200


def base_parts(ctes):
    m = re.search(r"^base AS \(\n(.*?)\n\),[ \t]*$", ctes, re.M | re.S)
    assert m, "no base step"
    lines = m.group(1).split("\n")
    i_from = next(i for i, l in enumerate(lines) if l.strip().startswith("FROM "))
    i_where = next(i for i, l in enumerate(lines) if l.strip().startswith("WHERE "))
    assert i_from < i_where
    frm = " ".join(l.strip() for l in lines[i_from:i_where])[len("FROM "):]
    conds = []
    for l in lines[i_where:]:
        s = l.strip()
        depth = (conds[-1].count("(") - conds[-1].count(")")) if conds else 0
        if s.startswith("WHERE ") and not conds:
            conds.append(s[len("WHERE "):])
        elif s.startswith("AND ") and depth == 0:
            conds.append(s[len("AND "):])
        else:
            conds[-1] += " " + s
    return frm, conds


def flow_queries(db):
    import extract
    ctes = extract.cohort_ctes(db)
    frm, conds = base_parts(ctes)
    assert len(conds) == len(FLOW_LABELS[db]), (db, len(conds), conds)
    src = frm.split()[0]
    steps = [(CAND[db], f"WITH {ctes}\nSELECT count(*) FROM {src}")]
    if " JOIN " in f" {frm.upper()} ":
        steps.append((JOIN, f"WITH {ctes}\nSELECT count(*) FROM {frm}"))
    for k, lab in enumerate(FLOW_LABELS[db], 1):
        steps.append((lab, f"WITH {ctes}\nSELECT count(*) FROM {frm} WHERE " + " AND ".join(f"({c})" for c in conds[:k])))
    steps.append(("at least 10 of the 21 tests measured in 0-24 h (extracted)", f"WITH {ctes}\nSELECT count(*) FROM expo"))
    return steps, f"WITH {ctes}\nSELECT count(*) FROM base", conds


def flow():
    import extract
    s1 = open(os.path.join(RESULTS, "cohorts.txt"), encoding="utf-8").read()
    L = ["0 figure values | flow | step counts of each pre-specified cohort query, as extraction runs it; remaining and excluded "
         "counts each masked on their exact values"]
    for db in DBS:
        con = extract.connect(extract.PATHS[db], memory_limit="4GB", threads=4)
        try:
            steps, qbase, _ = flow_queries(db)
            prev = None
            for i, (lab, sql) in enumerate(steps):
                n = con.execute(sql).fetchone()[0]
                L.append(f"{db} | figure flow | step {i} | {lab} | remaining {mask(n)}" +
                         ("" if prev is None else f" | excluded {mask(prev - n)}"))
                if i == len(steps) - 2:
                    last_base = n
                prev = n
            nbase = con.execute(qbase).fetchone()[0]
            m = re.search(rf"^{db} \| flow \| extracted \(>=10 of 21\) (\S+)", s1, re.M)
            L.append(f"{db} | figure flow check | last base step equals the cohort query's base: {last_base == nbase} | extracted equals "
                     f"results/cohorts.txt: {bool(m) and m.group(1) == mask(prev)}")
        finally:
            con.close()
    write_lines(os.path.join(S.OUT, "figure_flow.txt"), L)


def smoother_at(y, p, grid):
    lp = M.logit(p)
    k = M.knots4(lp)
    fit = LogisticRegression(penalty=None, max_iter=5000).fit(M.rcs(lp, k), y)
    return fit.predict_proba(M.rcs(M.logit(grid), k))[:, 1]


def calibration_lines(db, nm, state, y, p):
    out = []
    grid = np.quantile(p, np.linspace(0.025, 0.975, 20))
    est = smoother_at(y, p, grid)
    rng = np.random.default_rng(SEED)
    boots = []
    for _ in range(N_BAND):
        idx = rng.integers(0, len(y), len(y))
        if y[idx].sum() < 10 or (len(idx) - y[idx].sum()) < 10:
            continue
        try:
            boots.append(smoother_at(y[idx], p[idx], grid))
        except Exception:
            continue
    lo, hi = np.percentile(np.array(boots), [2.5, 97.5], axis=0)
    out.append(f"{db} | figure calibration curve | {nm.upper()} | {state} | {len(boots)} of {N_BAND} resamples | predicted: observed "
               "(95% band) | " + ", ".join(f"{g:.3f}: {e:.3f} ({a:.3f} to {b:.3f})" for g, e, a, b in zip(grid, est, lo, hi)))
    cells = []
    for g, idx in enumerate(np.array_split(np.argsort(p, kind="stable"), 10), 1):
        n, e = len(idx), int(y[idx].sum())
        if e >= 10 and n - e >= 10:
            wl, wh = M.wilson(e, n)
            obs = f"{e / n:.3f} ({wl:.3f} to {wh:.3f})"
        else:
            obs = "masked"
        cells.append(f"tenth {g}: n {mask(n)}, predicted {p[idx].mean():.3f}, observed {obs}")
    out.append(f"{db} | figure calibration tenths | {nm.upper()} | {state} | " + " | ".join(cells))
    edges = np.linspace(0, 1, 21)
    for outcome, word in ((1, "with"), (0, "without")):
        h, _ = np.histogram(p[y == outcome], bins=edges)
        out.append(f"{db} | figure risk distribution | {nm.upper()} | {state} | {word} the outcome | 20 bins of 0.05 from 0 | "
                   + " ".join(mask(v) for v in h))
    return out


def detail():
    L = ["0 figure values | primary set, calibration detail, 'treat all', hospital-group folds; the models, "
         "predictions and folds of the secondary analyses"]
    s3 = set(open(os.path.join(S.OUT, "secondary.txt"), encoding="utf-8").read().split("\n"))
    mats = {db: S.load(db) for db in DBS}
    L.append("== primary set")
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = S.aset(m)
        d = d[d["y_comp"].notna()]
        L.append(f"{db} | figure flow | at least 15 of the 21 tests after cleaning (primary set) | remaining {mask(len(d))} | "
                 f"excluded {mask(len(m) - len(d))} | events {mask(int(d['y_comp'].sum()))} | matrix rows {mask(len(m))}")
    L.append("== calibration of the transported models")
    mm = mats.get("mimiciv")
    for db in [x for x in DBS if x != "mimiciv"]:
        mt = mats.get(db)
        if mm is None or mt is None:
            continue
        dm, dt, tests = S.transport_inputs(mm, mt, db)
        des = M.Design("mimiciv", tests, m0=M.TRANSPORT_M0, fi="fi_tr", inten_kind="pct").fit(dm)
        ym, yt = dm["y_comp"].astype(int).values, dt["y_comp"].astype(int).values
        p = {part: M.fit_predict(des.matrix(dm, part), ym, des.matrix(dt, part), None) for part in ("m1", "m2")}
        for nm in ("m1", "m2"):
            c = M.calib_summary(yt, p[nm])
            old = (f"{db} | B4 calibration of {nm.upper()} | intercept {c['itc']:.3f} | slope {c['slope']:.3f} | O/E "
                   f"{c['oe']:.3f} | ICI {c['ici']:.4f} | smoothed curve, predicted: observed "
                   + ", ".join(f"{a:.3f}: {b:.3f}" for a, b in c["curve"]))
            L.append(f"{db} | figure check | {nm.upper()} as transported: the calibration line equals results/secondary.txt: {old in s3}")
            L += calibration_lines(db, nm, "as transported", yt, p[nm])
            L += calibration_lines(db, nm, "after recalibration", yt, M.recal_oof(yt, p[nm], SEED))
    L.append("== decision-curve reference (aged 65+)")
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = S.aset(m)
        d = d[d["y_comp"].notna()].reset_index(drop=True)
        y = d["y_comp"].astype(int).values[(d["age"] >= 65).values]
        n, e = len(y), int(y.sum())
        if n < 50:
            L.append(f"{db} | figure treat all (aged 65+) | fewer than 50 patients aged 65 or older (no decision curve)")
        elif e < 10 or n - e < 10:
            L.append(f"{db} | figure treat all (aged 65+) | n {mask(n)} | events {mask(e)} | masked")
        else:
            prev = e / n
            nb = prev - (1 - prev) * THRESHOLDS / (1 - THRESHOLDS)
            L.append(f"{db} | figure treat all (aged 65+) | n {mask(n)} | events {mask(e)} | event rate {pct(e, n)}% | thresholds "
                     + ", ".join(f"{t:.2f}" for t in THRESHOLDS) + " | treat all " + " ".join(f"{v:.3f}" for v in nb))
    L.append("== hospital-group folds (eICU-CRD)")
    me = mats.get("eicu")
    if me is not None and me["site"].notna().any():
        de = S.aset(me)
        de = de[de["site"].notna()].reset_index(drop=True)
        d = de[de["y_comp"].notna()].reset_index(drop=True)
        y = d["y_comp"].astype(int).values
        des = M.Design(**S.dkw("eicu")).fit(d)
        X1, X2 = des.matrix(d, "m1"), des.matrix(d, "m2")
        C = S.C_of("ML" if y.sum() / X2.shape[1] >= 10 else "ridge")
        groups = d["site"].astype(str).values
        folds = StratifiedGroupKFold(10, shuffle=True, random_state=SEED).split(X1, y, groups)
        for k, (tr, te) in enumerate(folds, 1):
            nh = len(set(groups[te]))
            if y[te].sum() < 10 or (len(te) - y[te].sum()) < 10:
                L.append(f"eicu | figure hospital-group fold {k} | hospitals {nh} | not evaluable (fewer than 10 with or "
                         "without the outcome)")
                continue
            r = M.deltas(y[te], M.fit_predict(X1[tr], y[tr], X1[te], C, SEED), M.fit_predict(X2[tr], y[tr], X2[te], C, SEED),
                         200, SEED)
            L.append(f"eicu | figure hospital-group fold {k} | hospitals {nh} | n {mask(len(te))} | events {mask(y[te].sum())} | "
                     f"dAUC {S.f3(r['est'])} ({S.f3(r['lo'])} to {S.f3(r['hi'])})")
        L.append(f"eicu | figure check | the pooled hospital-group line equals results/secondary.txt: {S.iecv_line(de) in s3}")
    write_lines(os.path.join(S.OUT, "figure_detail.txt"), L)


if __name__ == "__main__":
    cmd = S.ARGS[0]
    os.makedirs(S.OUT, exist_ok=True)
    {"flow": flow, "detail": detail}[cmd]()
