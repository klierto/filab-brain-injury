import json
import os
import sys

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedGroupKFold

import models as M
from common import (ABSENT, DBS, POOLED, WORK, REF, RESULTS, SEED, SYSTEMS, T17, T21, T25, US_SPLIT, mask, pct,
                    write_lines)

ARGS = sys.argv[1:]
SRC = WORK
OUT = RESULTS
ENV = os.environ.get
N_REP = int(ENV("FILAB_NREP", "20"))
N_BOOT = int(ENV("FILAB_NBOOT", "2000"))
N_PROC = int(ENV("FILAB_NPROC", "200"))
N_FAST = int(ENV("FILAB_NFAST", "5"))
N_PLACEBO = int(ENV("FILAB_NPLACEBO", "200"))
N_MI = int(ENV("FILAB_NMI", "5"))
N_MI_REP = int(ENV("FILAB_NMIREP", "2"))
N_HGB_REP = int(ENV("FILAB_NHGB", "5"))
N_FIB = int(ENV("FILAB_NFIB", "200"))
BOOT_FAST = max(200, N_BOOT // 2)
CUTS, LABELS = [0, 0.2, 0.3, 0.4, 1.01], ["<0.2", "0.2-0.3", "0.3-0.4", ">=0.4"]


def load(db):
    p = os.path.join(SRC, f"{db}_matrix.parquet")
    return pd.read_parquet(p) if os.path.exists(p) else None


def aset(m, n_col="n21", minimum=15):
    return m[m[n_col] >= minimum].reset_index(drop=True)


def f3(x):
    return "NA" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.3f}"


def f4(x):
    return "NA" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:+.4f}"


def bands(fi):
    return pd.cut(fi, CUTS, labels=LABELS, right=False)


def dkw(db, **kw):
    base = dict(db=db, tests=T21, m0=None, inten=True, fi="fi21", extra=None, inten_kind="log", comp_prefix="v_",
                m0_extra=())
    base.update(kw)
    return base


def C_of(method):
    return None if method == "ML" else "tune"


def l21(d, db, y="y_comp", compare=("m1", "m2"), n_rep=None, n_boot=None, proc=0, groups_col=None, seed=SEED,
        return_preds=False, **kw):
    n_rep = n_rep or N_REP
    n_boot = n_boot or N_BOOT
    d = d[d[y].notna()].reset_index(drop=True)
    yv = d[y].astype(int).values
    if len(d) < 50 or yv.sum() < 10 or (len(yv) - yv.sum()) < 10:
        return {"est": np.nan, "se": np.nan, "lo": np.nan, "hi": np.nan, "n": len(d), "events": int(yv.sum()),
                "method": "too few"}
    kwargs = dkw(db, **kw)
    des = M.Design(**kwargs).fit(d)
    X1, X2 = des.matrix(d, compare[0]), des.matrix(d, compare[1])
    method = "ML" if yv.sum() / max(X1.shape[1], X2.shape[1]) >= 10 else "ridge"
    C = C_of(method)
    groups = d[groups_col].astype(str).values if groups_col else None
    p1 = M.oof(X1, yv, C, n_rep, 10, seed, groups=groups)
    p2 = M.oof(X2, yv, C, n_rep, 10, seed, groups=groups)
    r = M.deltas(yv, p1, p2, n_boot, seed + 7) if groups is None else M.deltas_cluster(yv, p1, p2, groups, n_boot, seed + 7)
    out = dict(r, n=len(d), events=int(yv.sum()), method=method, rep=n_rep,
               lr=M.lr_test(X1, X2, yv) if method == "ML" else None)
    if proc:
        pb = M.boot_procedure(d, kwargs, compare, yv, C, proc, seed + 11)
        out.update(lo_oof=r["lo"], hi_oof=r["hi"], se_oof=r["se"], se=pb["se"], lo=r["est"] - 1.96 * pb["se"],
                   hi=r["est"] + 1.96 * pb["se"], proc=pb, interval=f"whole-procedure bootstrap, {proc} replicates")
    if return_preds:
        out["preds"] = (d, yv, p1, p2, des)
    return out


def line(name, r):
    if r.get("method") == "too few":
        return f"{name} | n {mask(r['n'])} | events {mask(r['events'])} | not estimated (too few)"
    lr = r.get("lr")
    lrs = f" | LR {lr[0]:.1f} on {lr[1]} df, p {lr[2]:.3g}" if lr and lr[1] > 0 else ""
    oofs = f" | out-of-fold bootstrap {f3(r['lo_oof'])} to {f3(r['hi_oof'])}" if "lo_oof" in r else ""
    return (f"{name} | n {mask(r['n'])} | events {mask(r['events'])} | {r['method']} | {r['rep']} repeats | "
            f"AUC first {f3(r['auc1'])} second {f3(r['auc2'])} | dAUC {f3(r['est'])} ({f3(r['lo'])} to {f3(r['hi'])}; "
            f"{r['interval']}){oofs} | d mean log-loss {f4(r['dll'])} ({f4(r['dll_lo'])} to {f4(r['dll_hi'])}) | "
            f"d scaled Brier {f4(r['dsb'])} ({f4(r['dsb_lo'])} to {f4(r['dsb_hi'])}){lrs} | {M.reading(r['lo'], r['hi'])}")


def boot_sub(y, p1, p2, n_boot, seed):
    if len(y) < 30 or y.sum() < 5 or (len(y) - y.sum()) < 5:
        return {"est": np.nan, "lo": np.nan, "hi": np.nan}
    return M.deltas(y, p1, p2, n_boot, seed)


def panel_fi(d, tests):
    k = d[["v_" + t for t in tests]].notna().sum(axis=1)
    s = d[["d_" + t for t in tests]].sum(axis=1, min_count=1)
    return (s / k.where(k > 0)).astype(float), k


def transport_inputs(mm, mt, db):
    tests = [t for t in T21 if t not in ABSENT.get(db, []) and mt["v_" + t].notna().sum() >= 20]
    dm, dt = mm.copy(), mt.copy()
    dm["fi_tr"], dm["n_tr"] = panel_fi(dm, tests)
    dt["fi_tr"], dt["n_tr"] = panel_fi(dt, tests)
    return dm[dm["n_tr"] >= 15].reset_index(drop=True), dt[dt["n_tr"] >= 15].reset_index(drop=True), tests


def run_benchmark():
    import benchmark
    benchmark.main()


def per_test_lines(d, db):
    out = []
    sex = d["sex"].fillna("M")
    for t in T25:
        v = d["v_" + t]
        n = int(v.notna().sum())
        if n < 10:
            out.append(f"{db} | F7 per-test | {t} | n {mask(n)} | values masked (fewer than 10 measured)")
            continue
        q = v.quantile([0.25, 0.5, 0.75])
        k = int(d["d_" + t].sum())
        cell = (f"median {q[0.5]:.3g} (IQR {q[0.25]:.3g}-{q[0.75]:.3g}) | outside the reference limits {mask(k)} ({pct(k, n)}%)")
        r = REF[t]
        if t in T21:
            lo = np.where(sex == "F", r["F"][0], r["M"][0]) if isinstance(r, dict) else r[0]
            hi = np.where(sex == "F", r["F"][1], r["M"][1]) if isinstance(r, dict) else r[1]
            if db == "sicdb" and t == "inr":
                hi = max(hi, 1.2)
            low, high = int(((v < lo) & v.notna()).sum()), int(((v > hi) & v.notna()).sum())
            cell += f" | below {pct(low, n)}% | above {pct(high, n)}%"
        out.append(f"{db} | F7 per-test | {t} | n {mask(n)} | {cell}")
    return out


def describe_cohorts():
    L = ["0 cohorts | cohorts and distributions, no outcomes; rows marked F7 belong to the setting table"]
    for db in DBS + ["jinhua_i62"]:
        m = load(db)
        if m is None:
            L.append(f"{db} | matrix not found")
            continue
        d = aset(m)
        L.append(f"== {db}")
        L.append(f"{db} | flow | extracted (>=10 of 21) {mask(len(m))} | primary set (>=15 of 21) {mask(len(d))} | "
                 f">=15 of 25 {mask((m['n25'] >= 15).sum())} | >=15 of 17 {mask((m['n17'] >= 15).sum())} | "
                 f">=10 of 21 {mask((m['n21'] >= 10).sum())}")
        for t in T25:
            k = int(d["v_" + t].notna().sum())
            L.append(f"{db} | F7 availability | {t} | {mask(k)} ({pct(k, len(d))}%)")
        L += per_test_lines(d, db)
        fi = d["fi21"]
        q = np.nanquantile(fi, [0.1, 0.25, 0.5, 0.75, 0.9]) if len(d) else [np.nan] * 5
        L.append(f"{db} | F7 FI-Lab | mean {fi.mean():.3f} | SD {fi.std():.3f} | deciles 10/25/50/75/90: " + " / ".join(f"{x:.3f}" for x in q))
        b = bands(fi)
        L.append(f"{db} | FI-Lab bands (right-open) | " + " | ".join(f"{x} {mask((b == x).sum())}" for x in LABELS))
        n21 = d["n21"]
        L.append(f"{db} | F7 tests measured | median {n21.median():.0f} | 15-18 {mask(((n21 >= 15) & (n21 <= 18)).sum())} | "
                 f"19-21 {mask((n21 >= 19).sum())}")
        li = np.log1p(d["n_items"].astype(float))
        L.append(f"{db} | F7 testing intensity | items median {d['n_items'].median():.0f} (IQR {d['n_items'].quantile(.25):.0f}-"
                 f"{d['n_items'].quantile(.75):.0f}) | SD of log(1+items) {li.std():.3f} | draws median {d['n_draws'].median():.0f}")
        for v in ("gcs_motor", "sbp_min", "spo2_min"):
            if d[v].notna().any():
                k = int(d[v].notna().sum())
                L.append(f"{db} | F7 completeness | {v} {mask(k)} ({pct(k, len(d))}%) | missing values take their own category")
        for v in ("vent24", "vaso24", "aline24", "op24", "ct24"):
            if d[v].notna().any():
                k = int((d[v] == 1).sum())
                L.append(f"{db} | covariate | {v} {mask(k)} ({pct(k, len(d))}%)")
        L.append(f"{db} | F7 ABI type | " + " | ".join(f"{a} {mask((d['abi_type'] == a).sum())}" for a in ["isch", "ich", "sah", "tbi", "arrest", "other"])
                 + f" | more than one {mask(d['abi_multi'].sum())}")
        L.append(f"{db} | F7 age | median {d['age'].median():.0f} | 65-79 {mask(((d['age'] >= 65) & (d['age'] < 80)).sum())} | "
                 f">=80 {mask((d['age'] >= 80).sum())} | female {mask((d['sex'] == 'F').sum())}")
        if d["placebo"].notna().any():
            L.append(f"{db} | placebo population (18-44, no chronic Charlson condition) | {mask(d['placebo'].fillna(0).sum())}")
        if d["sev_score"].notna().any():
            k = int(d["sev_score"].notna().sum())
            nm = "first-day SOFA" if db == "mimiciv" else "APACHE IVa acute physiology score"
            L.append(f"{db} | F2 {nm} available | {mask(k)} ({pct(k, len(d))}%) | median {d['sev_score'].median():.0f}")
        if d["charlson"].notna().any():
            c = d["charlson"]
            L.append(f"{db} | F3 Charlson score available | {mask(c.notna().sum())} | 0 {mask((c == 0).sum())} | "
                     f"1-2 {mask(((c >= 1) & (c <= 2)).sum())} | >=3 {mask((c >= 3).sum())}")
        if db == "eicu" and d["site"].notna().any():
            s = d["site"].value_counts()
            L.append(f"eicu | B3 hospitals with an included patient {len(s)} | patients per hospital median {mask(np.median(s))} | "
                     f"hospitals with >=20 patients {(s >= 20).sum()} | hospitals with <10 patients {(s < 10).sum()}")
        if db == "mimiciv":
            k = int((d["n_pre"] >= 15).sum())
            L.append(f"{db} | pre-injury FI-Lab evaluable (>=15 of 21, most recent values 7-365 days before) | {mask(k)} ({pct(k, len(d))}%)")
            k2 = int((d["n_pre_day"] >= 15).sum())
            L.append(f"{db} | pre-injury FI-Lab from a single prior day with >=15 tests | {mask(k2)} | the single-day "
                     f"sensitivity analysis runs (at least 300): {k2 >= 300}")
    write_lines(os.path.join(OUT, "cohorts.txt"), L)


def primary_analysis():
    L = ["0 primary | primary analysis: dAUC of M2 (M1 + FI-Lab) over M1 for the primary composite; "
         f"{N_REP} repeats of 10-fold cross-validation; interval from the whole-procedure bootstrap ({N_PROC})"]
    mats = {db: load(db) for db in DBS}
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        e = int(d["y_comp"].sum())
        L.append(f"{db} | F7 primary events | {mask(e)} of {mask(len(d))} ({pct(e, len(d))}%)")
        if db in US_SPLIT and d["y_split"].notna().any():
            k = int((d["y_split"] == 2).sum())
            L.append(f"{db} | F7 recorded withdrawal-first share among composite events | {mask(k)} ({pct(k, e)}%)")
        if db == "mimiciv" and d["proxy_first"].notna().any():
            pf = d["proxy_first"] == 1
            k = int(pf.sum())
            L.append(f"mimiciv | extubation within 24 h before death, first withdrawal act by day 30 | {mask(k)} | reintubated before "
                     f"death {mask(int(d.loc[pf, 'proxy_reint'].sum()))} | also comfort-measures status after time zero "
                     f"{pct(int(d.loc[pf, 'proxy_cmo'].sum()), k)}% | also a palliative marker {pct(int(d.loc[pf, 'proxy_pal'].sum()), k)}%")
        k = int(d["y_death30"].sum())
        L.append(f"{db} | B7 in-hospital death by day 30, events | {mask(k)}")
    est = {}
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        r = l21(aset(m), db, proc=N_PROC)
        L.append(line(f"{db} | L21 primary", r))
        rc = l21(aset(m), db, compare=("m0", "m0fi"))
        L.append(line(f"{db} | conventional association (M0 + FI-Lab against M0)", rc))
        r["conv"] = rc
        est[db] = r
    ok = [d for d in POOLED if d in est and not np.isnan(est[d]["est"])]
    if len(ok) >= 2:
        pool = M.reml_pool([est[d]["est"] for d in ok], [est[d]["se"] for d in ok])
        per = [(est[d]["est"], est[d]["lo"], est[d]["hi"]) for d in ok]
        L.append(f"pooled primary databases ({', '.join(ok)}) | REML dAUC {f3(pool['est'])} ({f3(pool['lo'])} to {f3(pool['hi'])}) | "
                 f"HKSJ {f3(pool.get('hksj_lo'))} to {f3(pool.get('hksj_hi'))} | fixed {f3(pool['fe_est'])} "
                 f"({f3(pool['fe_lo'])} to {f3(pool['fe_hi'])}) | tau2 {pool['tau2']:.2e} | I2 {pool.get('I2', float('nan')):.2f} | "
                 f"prediction interval {f3(pool.get('pi_lo'))} to {f3(pool.get('pi_hi'))}")
        shown = M.direction_shown(pool["lo"], pool["hi"], per)
        L.append(f"pooled primary databases | direction rule: {shown} | reading: {M.reading(pool['lo'], pool['hi'])}")
        if "eicu" in ok:
            same = bool(np.sign(est["eicu"]["est"]) == np.sign(pool["est"]))
            L.append(f"pooled primary databases | eICU-CRD, the only independent US setting (CareVue is MIMIC-IV's hospital in an earlier "
                     f"era), points the same way as the pooled estimate: {same}")
        cv = [d for d in ok if not np.isnan(est[d]["conv"]["est"])]
        cpool = M.reml_pool([est[d]["conv"]["est"] for d in cv], [est[d]["conv"]["se"] for d in cv]) if len(cv) >= 2 else None
        cshown = M.direction_shown(cpool["lo"], cpool["hi"], [(est[d]["conv"]["est"], est[d]["conv"]["lo"], est[d]["conv"]["hi"]) for d in cv]) if cpool else "not estimated"
        if cpool:
            L.append(f"pooled primary databases | conventional association | REML dAUC {f3(cpool['est'])} ({f3(cpool['lo'])} to {f3(cpool['hi'])}) | direction rule: {cshown}")
        if shown.startswith("shown (gain"):
            rd = "(a) the pre-specified index improves the additive spline model of its own tests"
        elif pool["lo"] > 0:
            rd = ("a pooled gain that is not replicated across the databases: "
                  "no pre-specified reading")
        elif pool["hi"] < 0:
            rd = "loss: the index makes the additive model of its tests worse out of sample"
        elif pool["hi"] < 0.01:
            rd = "(b) precise null: a gain of 0.01 or more over the additive model of its tests is excluded"
        else:
            rd = "insufficient evidence"
        if not shown.startswith("shown (gain") and cshown.startswith("shown (gain"):
            rd += " | (d) the conventional association is shown and the gain over the components is not: both are written up"
        L.append(f"primary reading | {rd}")
        est["pooled"] = {k: pool[k] for k in ("est", "lo", "hi", "se")}
    if "jinhua" in est:
        jr = est["jinhua"]
        L.append(f"Chinese pair reference (JinhuaNSICU) | reading: {M.reading(jr['lo'], jr['hi'])}")
        mz = mats.get("zjpph")
        if mz is not None and "zjpph" in est:
            rz = est["zjpph"]
            rnc = l21(aset(mz), "zjpph", y="y_comp_nc")
            L.append(line("zjpph | 'Not cured' counted as terminal (D7)", rnc))
            same = (np.sign(rz["est"]) == np.sign(rnc["est"])) if not np.isnan(rnc["est"]) else False
            agrees = bool(same and np.sign(rz["est"]) == np.sign(jr["est"]))
            L.append(f"Chinese pair replication (D7) | ZJPPH readings point the same way: {bool(same)} | same way as JinhuaNSICU: {agrees}"
                     f" | ZJPPH counts as replicating: {agrees}")
            fe = M.reml_pool([jr["est"], rz["est"]], [jr["se"], rz["se"]])
            L.append(f"Chinese pair two-database summary (fixed effect) | {f3(fe['fe_est'])} ({f3(fe['fe_lo'])} to {f3(fe['fe_hi'])})")
        if "pooled" in est:
            c1, c2 = est["pooled"], jr
            s1, s2_ = c1["lo"] > 0, c2["lo"] > 0
            n1, n2 = c1["hi"] < 0.01, c2["hi"] < 0.01
            rd = ("(a) shown in both" if s1 and s2_ else
                  "(b) shown in the primary databases and a precise null here: heterogeneity between settings, read with the testing-intensity premise"
                  if s1 and n2 else "(c) not shown in either" if not s1 and not s2_ else "(d) shown here only" if s2_ and n1
                  else "no reading among (a)-(d): see the intervals")
            L.append(f"overall reading (Chinese pair against the primary databases) | {rd}")
    with open(os.path.join(OUT, "primary_estimates.json"), "w", encoding="utf-8") as f:
        json.dump({k: {kk: (None if (isinstance(vv, float) and np.isnan(vv)) else vv) for kk, vv in v.items()
                       if kk in ("est", "se", "lo", "hi", "method")} for k, v in est.items()}, f, indent=1)
    write_lines(os.path.join(OUT, "primary.txt"), L)


def iecv_line(de, seed=SEED):
    d = de[de["y_comp"].notna()].reset_index(drop=True)
    y = d["y_comp"].astype(int).values
    des = M.Design(**dkw("eicu")).fit(d)
    X1, X2 = des.matrix(d, "m1"), des.matrix(d, "m2")
    C = C_of("ML" if y.sum() / X2.shape[1] >= 10 else "ridge")
    groups = d["site"].astype(str).values
    est, se = [], []
    for tr, te in StratifiedGroupKFold(10, shuffle=True, random_state=seed).split(X1, y, groups):
        if y[te].sum() < 10 or (len(te) - y[te].sum()) < 10:
            continue
        r = M.deltas(y[te], M.fit_predict(X1[tr], y[tr], X1[te], C, seed), M.fit_predict(X2[tr], y[tr], X2[te], C, seed), 200, seed)
        est.append(r["est"])
        se.append(r["se"])
    if len(est) < 3:
        return "eicu | B3 hospital-group folds | too few evaluable folds"
    p = M.reml_pool(est, se)
    return (f"eicu | B3 hospital-group folds (one repeat, {len(est)} evaluable folds) | REML dAUC {f3(p['est'])} ({f3(p['lo'])} to "
            f"{f3(p['hi'])}) | tau2 {p['tau2']:.2e} | I2 {p.get('I2', float('nan')):.2f} | prediction interval "
            f"{f3(p.get('pi_lo'))} to {f3(p.get('pi_hi'))}")


def key_secondary(L, mats, s2):
    fast = dict(n_rep=N_FAST, n_boot=BOOT_FAST)
    acc = {}
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        L.append(line(f"{db} | B1 thresholds: M1 + deficit indicators against M1", l21(d, db, compare=("m1", "m1i"), **fast)))
        acc[db] = l21(d, db, compare=("m1i", "m2i"), **fast)
        L.append(line(f"{db} | B1 accumulation: M1 + deficit indicators + FI-Lab against M1 + deficit indicators", acc[db]))
    ok = [d for d in POOLED if d in acc and not np.isnan(acc[d]["est"])]
    if len(ok) >= 2:
        p = M.reml_pool([acc[d]["est"] for d in ok], [acc[d]["se"] for d in ok])
        L.append(f"pooled primary databases | B1 accumulation | REML dAUC {f3(p['est'])} ({f3(p['lo'])} to {f3(p['hi'])}) | reading: {M.reading(p['lo'], p['hi'])}")
        prim = s2.get("pooled")
        if prim and prim.get("lo") is not None and prim["lo"] > 0:
            rule = ("the gain comes from reference-limit thresholds, not from accumulation" if (p["hi"] < 0.01 and p["lo"] <= 0)
                    else "accumulation adds beyond the thresholds" if p["lo"] > 0 else "the share of accumulation is not settled")
            L.append(f"pooled primary databases | B1 reading rule (the primary gain is shown) | {rule}")
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        L.append(line(f"{db} | B2 compression: B + FI-Lab against B + components (M1); negative values are the loss",
                      l21(d, db, compare=("m1", "bfi"), **fast)))
        L.append(line(f"{db} | B2 FI-Lab added to B (M0 + testing intensity)", l21(d, db, compare=("b", "bfi"), **fast)))
    mm = mats.get("mimiciv")
    if mm is not None:
        for other, absent in ABSENT.items():
            keep = [t for t in T21 if t not in absent]
            L.append(line(f"mimiciv | B2 compression on {other}'s panel (database-matched index)",
                          l21(aset(mm, f"n21_matched_{other}"), "mimiciv", compare=("m1", "bfi"), tests=keep,
                              fi=f"fi21_matched_{other}", **fast)))
    me = mats.get("eicu")
    if me is not None and me["site"].notna().any():
        de = aset(me)
        de = de[de["site"].notna()].reset_index(drop=True)
        L.append(line("eicu | B3 L21 by hospital (stratified group 10-fold)", l21(de, "eicu", groups_col="site", n_rep=N_REP, n_boot=BOOT_FAST)))
        L.append(line("eicu | B3 compression by hospital", l21(de, "eicu", compare=("m1", "bfi"), groups_col="site", n_rep=N_REP, n_boot=BOOT_FAST)))
        L.append(iecv_line(de))
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        nm = " (death by day 30 in any place, as the primary there)" if db in ("aumc", "sicdb") else ""
        L.append(line(f"{db} | B7 in-hospital death by day 30{nm}", l21(aset(m), db, y="y_death30", n_rep=N_REP, n_boot=BOOT_FAST)))


def transport(L, mats):
    mm = mats.get("mimiciv")
    if mm is None:
        return
    for db in [x for x in DBS if x != "mimiciv"]:
        mt = mats.get(db)
        if mt is None:
            continue
        dm, dt, tests = transport_inputs(mm, mt, db)
        des = M.Design("mimiciv", tests, m0=M.TRANSPORT_M0, fi="fi_tr", inten_kind="pct").fit(dm)
        ym, yt = dm["y_comp"].astype(int).values, dt["y_comp"].astype(int).values
        p = {part: M.fit_predict(des.matrix(dm, part), ym, des.matrix(dt, part), None) for part in ("m1", "m2")}
        r = M.deltas(yt, p["m1"], p["m2"], BOOT_FAST, SEED)
        rr = M.deltas(yt, M.recal_oof(yt, p["m1"], SEED), M.recal_oof(yt, p["m2"], SEED), BOOT_FAST, SEED)
        L.append(f"{db} | B4 transport (MIMIC-IV models unchanged; panel of {len(tests)} tests on both sides) | n {mask(len(dt))} | "
                 f"events {mask(yt.sum())} | AUC M1 {f3(r['auc1'])} M2 {f3(r['auc2'])} | dAUC {f3(r['est'])} ({f3(r['lo'])} to "
                 f"{f3(r['hi'])}) | d mean log-loss {f4(r['dll'])} ({f4(r['dll_lo'])} to {f4(r['dll_hi'])}) | d scaled Brier "
                 f"{f4(r['dsb'])} ({f4(r['dsb_lo'])} to {f4(r['dsb_hi'])}) | {M.reading(r['lo'], r['hi'])}")
        L.append(f"{db} | B4 after recalibration in the target (cross-validated intercept and slope) | d mean log-loss "
                 f"{f4(rr['dll'])} ({f4(rr['dll_lo'])} to {f4(rr['dll_hi'])}) | d scaled Brier {f4(rr['dsb'])} ({f4(rr['dsb_lo'])} to {f4(rr['dsb_hi'])})")
        for nm in ("m1", "m2"):
            c = M.calib_summary(yt, p[nm])
            L.append(f"{db} | B4 calibration of {nm.upper()} | intercept {c['itc']:.3f} | slope {c['slope']:.3f} | O/E {c['oe']:.3f} | "
                     f"ICI {c['ici']:.4f} | smoothed curve, predicted: observed " + ", ".join(f"{a:.3f}: {b:.3f}" for a, b in c["curve"]))


def representation(L, mats):
    reps = [("index", "bfi"), ("indicators", "bi"), ("components", "m1"), ("components + index", "m2")]
    for db in ("mimiciv", "eicu", "carevue", "jinhua"):
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        d = d[d["y_comp"].notna()].reset_index(drop=True)
        y = d["y_comp"].astype(int).values
        des = M.Design(**dkw(db)).fit(d)
        X = {p: des.matrix(d, p) for p in ("b", "bfi", "bi", "m1", "m2")}
        C = C_of("ML" if y.sum() / X["m2"].shape[1] >= 10 else "ridge")
        pb = M.oof(X["b"], y, C, N_HGB_REP, 10, SEED)
        cells = [f"B additive AUC {f3(M.wauc(y, pb))} log-loss {M.logloss(y, pb):.4f}"]
        pr = {}
        for learner in ("logit", "hgb"):
            for name, part in reps:
                q = M.oof(X[part], y, C if learner == "logit" else None, N_HGB_REP, 10, SEED, learner=learner)
                pr[(learner, name)] = q
                cells.append(f"{name}, {'additive' if learner == 'logit' else 'boosted'}: AUC {f3(M.wauc(y, q))} log-loss "
                             f"{M.logloss(y, q):.4f} scaled Brier {M.scaled_brier(y, q):.4f}")
        L.append(f"{db} | B6 representation table ({N_HGB_REP} repeats of 10-fold) | n {mask(len(d))} | events {mask(y.sum())} | " + " | ".join(cells))
        for learner in ("logit", "hgb"):
            lab = "additive" if learner == "logit" else "boosted"
            for nm, a, b in (("index against components", "components", "index"),
                             ("components + index against components", "components", "components + index")):
                r = M.deltas(y, pr[(learner, a)], pr[(learner, b)], BOOT_FAST, SEED)
                L.append(f"{db} | B6 {lab}: {nm} | dAUC {f3(r['est'])} ({f3(r['lo'])} to {f3(r['hi'])}) | d mean log-loss "
                         f"{f4(r['dll'])} ({f4(r['dll_lo'])} to {f4(r['dll_hi'])}) | {M.reading(r['lo'], r['hi'])}")


def split_lines(L, db, d, ycol, label):
    d = d[d[ycol].notna()].reset_index(drop=True)
    des = M.Design(**dkw(db)).fit(d)
    X1, X2 = des.matrix(d, "m1"), des.matrix(d, "m2")
    ys = d[ycol].astype(int).values
    C = C_of("ML" if d["y_comp"].sum() / X2.shape[1] >= 10 else "ridge")
    q1, q2 = M.oof(X1, ys, C, N_FAST, 10, SEED), M.oof(X2, ys, C, N_FAST, 10, SEED)
    for c, name in ((1, "death without a recorded withdrawal act"), (2, "withdrawal first")):
        yc = (ys == c).astype(int)
        r = boot_sub(yc, q1[:, c], q2[:, c], BOOT_FAST, SEED + c)
        L.append(f"{db} | {label} | {name} | events {mask(yc.sum())} | dAUC {f3(r['est'])} ({f3(r['lo'])} to {f3(r['hi'])}) | "
                 f"{M.reading(r['lo'], r['hi'])}")
    return X1, X2, ys, C, q1


def split(L, mats):
    for db in US_SPLIT:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        X1, X2, ys, C, q1 = split_lines(L, db, d, "y_split", f"split ({N_FAST} repeats)")
        rng = np.random.default_rng(SEED)
        idx1 = np.where(ys == 1)[0]
        for f in (0.25, 0.50):
            res = {1: [], 2: []}
            for rep in range(50):
                k = int(round(f * len(idx1)))
                w = q1[idx1, 2] / q1[idx1, 2].sum()
                move = rng.choice(idx1, k, replace=False, p=w) if k > 0 else np.array([], int)
                yb = ys.copy()
                yb[move] = 2
                b1, b2 = M.oof(X1, yb, C, 1, 10, SEED + rep), M.oof(X2, yb, C, 1, 10, SEED + rep)
                for c in (1, 2):
                    yc = (yb == c).astype(int)
                    res[c].append(M.wauc(yc, b2[:, c]) - M.wauc(yc, b1[:, c]))
            L.append(f"{db} | split scenario analysis (unrecorded withdrawal; scenarios, not bounds) | f {f} | death without withdrawal "
                     f"dAUC range {f3(min(res[1]))} to {f3(max(res[1]))} (median {f3(np.median(res[1]))}) | withdrawal dAUC range "
                     f"{f3(min(res[2]))} to {f3(max(res[2]))} (median {f3(np.median(res[2]))})")
        if db == "mimiciv" and d["y_split_noreint"].notna().any():
            split_lines(L, db, d, "y_split_noreint", "split without extubation-proxy cases reintubated before death")


def all_eight(L, s2):
    keys = [d for d in DBS if d in s2 and s2[d].get("est") is not None]
    if len(keys) >= 3:
        pool = M.reml_pool([s2[d]["est"] for d in keys], [s2[d]["se"] for d in keys])
        L.append(f"all databases ({len(keys)}; comparable and transport mixed) | REML dAUC {f3(pool['est'])} ({f3(pool['lo'])} to {f3(pool['hi'])})"
                 f" | prediction interval {f3(pool.get('pi_lo'))} to {f3(pool.get('pi_hi'))}")
        for out in keys:
            rest = [d for d in keys if d != out]
            p = M.reml_pool([s2[d]["est"] for d in rest], [s2[d]["se"] for d in rest])
            L.append(f"leave-one-out | without {out} | {f3(p['est'])} ({f3(p['lo'])} to {f3(p['hi'])})")


def pre_injury(L, mats):
    mm = mats.get("mimiciv")
    if mm is None:
        return
    for label, col, ncol, minimum in (("most recent value of each test, 7-365 days before", "fi_pre", "n_pre", 100),
                                      ("single prior day with at least 15 tests", "fi_pre_day", "n_pre_day", 300)):
        sub = aset(mm)
        sub = sub[sub[ncol] >= 15].reset_index(drop=True)
        if len(sub) < minimum:
            L.append(f"mimiciv | prior-encounter index ({label}) | n {mask(len(sub))} | not run (fewer than {minimum}, the pre-specified minimum)")
            continue
        y = sub["y_comp"].astype(int).values
        dA, dB, dC = (M.Design(**dkw("mimiciv")).fit(sub), M.Design(**dkw("mimiciv", extra=[col])).fit(sub),
                      M.Design(**dkw("mimiciv", fi=col)).fit(sub))
        XA, XB, XM1, XC = dA.matrix(sub, "m2"), dB.matrix(sub, "m2"), dA.matrix(sub, "m1"), dC.matrix(sub, "m2")
        C = C_of("ML" if y.sum() / XB.shape[1] >= 10 else "ridge")
        pA, pB, pM1, pC = (M.oof(X, y, C, N_REP, 10, SEED) for X in (XA, XB, XM1, XC))
        for nm, a, b in (("acute FI-Lab over M1", pM1, pA), ("prior-encounter index added to M2", pA, pB),
                         ("prior-encounter index over M1", pM1, pC), ("acute FI-Lab added to M1 + prior-encounter index (A6)", pC, pB)):
            r = M.deltas(y, a, b, BOOT_FAST, SEED)
            L.append(f"mimiciv | prior-encounter index ({label}) | n {mask(len(sub))} | events {mask(y.sum())} | {nm} | dAUC "
                     f"{f3(r['est'])} ({f3(r['lo'])} to {f3(r['hi'])}) | d mean log-loss {f4(r['dll'])} | {M.reading(r['lo'], r['hi'])} | selected sub-cohort")


def decision(L, mats):
    thresholds = np.arange(0.10, 0.51, 0.05)
    pooled = {"M1 minus FI-Lab": [], "M2 minus M1": []}
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        r = l21(aset(m), db, n_rep=N_REP, n_boot=200, return_preds=True)
        if "preds" not in r:
            continue
        d, y, p1, p2, des = r["preds"]
        p0 = M.oof(des.matrix(d, "m0"), y, C_of(r["method"]), N_REP, 10, SEED)
        fi = d["fi21"].values
        old = (d["age"] >= 65).values
        if old.sum() >= 50:
            k = int((fi[old] >= 0.4).sum())
            if k < 0.10 * old.sum():
                k = int(round(0.25 * old.sum()))
            yo = y[old]
            fl = {nm: np.argsort(-sc[old], kind="stable")[:k] for nm, sc in (("FI-Lab", fi), ("M1 risk", p1), ("M2 risk", p2))}
            rng = np.random.default_rng(SEED)
            diffs = []
            n_old = int(old.sum())
            for _ in range(500):
                s = rng.integers(0, n_old, n_old)
                yb = yo[s]
                rk = {nm: np.argsort(-(sc[old][s]), kind="stable")[:k] for nm, sc in (("FI-Lab", fi), ("M1 risk", p1), ("M2 risk", p2))}
                diffs.append((yb[rk["M1 risk"]].mean() - yb[rk["FI-Lab"]].mean(), yb[rk["M2 risk"]].mean() - yb[rk["M1 risk"]].mean()))
            diffs = np.array(diffs)
            L.append(f"{db} | matched-limit (aged 65+, k {mask(k)}) | observed risk among flagged: FI-Lab {pct(int(yo[fl['FI-Lab']].sum()), k)}% | "
                     f"M1 {pct(int(yo[fl['M1 risk']].sum()), k)}% | M2 {pct(int(yo[fl['M2 risk']].sum()), k)}% | M1 minus FI-Lab "
                     f"{np.mean(diffs[:, 0]):.3f} ({np.quantile(diffs[:, 0], .025):.3f} to {np.quantile(diffs[:, 0], .975):.3f}) | M2 minus M1 "
                     f"{np.mean(diffs[:, 1]):.3f} ({np.quantile(diffs[:, 1], .025):.3f} to {np.quantile(diffs[:, 1], .975):.3f})")
            if db in US_SPLIT:
                for j, key in enumerate(pooled):
                    pooled[key].append((db, float(np.mean(diffs[:, j])), float(np.std(diffs[:, j], ddof=1))))
            nb = {kk: M.net_benefit(yo, sc[old], thresholds) for kk, sc in (("M0", p0), ("M1", p1), ("M2", p2))}
            nb["FI-Lab>=0.4"] = M.net_benefit(yo, (fi[old] >= 0.4).astype(float), thresholds)
            L.append(f"{db} | decision curve (aged 65+) | thresholds {', '.join(f'{t:.2f}' for t in thresholds)} | " +
                     " | ".join(f"{kk} " + " ".join(f"{v:.3f}" for v in vals) for kk, vals in nb.items()))
        b = bands(d["fi21"])
        for ag, sel in (("65-79", (d["age"] >= 65) & (d["age"] < 80)), (">=80", d["age"] >= 80)):
            cells = []
            for band in LABELS:
                s = ((b == band) & sel).values
                n, e = int(s.sum()), int(y[s].sum())
                if e >= 10:
                    lo, hi = M.wilson(e, n)
                    cells.append(f"{band} {1000 * e / n:.0f} per 1,000 ({1000 * lo:.0f}-{1000 * hi:.0f}), n {mask(n)}")
                else:
                    cells.append(f"{band} masked, n {mask(n)}")
            L.append(f"{db} | absolute 30-day risk | age {ag} | " + " | ".join(cells))
        for ab in ["isch", "ich", "sah", "tbi", "arrest"]:
            s = (d["abi_type"] == ab).values
            n, e = int(s.sum()), int(y[s].sum())
            L.append(f"{db} | absolute 30-day risk | {ab} | " + (f"{1000 * e / n:.0f} per 1,000, n {mask(n)}" if e >= 10 else f"masked, n {mask(n)}"))
        subs = [("age <65", d["age"] < 65), ("age 65-79", (d["age"] >= 65) & (d["age"] < 80)), ("age >=80", d["age"] >= 80),
                ("ventilated at 24 h", d["vent24"] == 1), ("not ventilated", d["vent24"] == 0)]
        subs += [(f"ABI {a}", d["abi_type"] == a) for a in ["isch", "ich", "sah", "tbi", "arrest"]]
        subs += [("F4 female", d["sex"] == "F"), ("F4 male", d["sex"] == "M"),
                 ("F4 tests measured 15-18", (d["n21"] >= 15) & (d["n21"] <= 18)), ("F4 tests measured 19-21", d["n21"] >= 19)]
        if db == "mimiciv":
            subs += [(f"era {e}", d["era"] == e) for e in sorted(d["era"].dropna().unique())]
        for name, sel in subs:
            s = sel.values
            rr = boot_sub(y[s], p1[s], p2[s], 500, SEED)
            L.append(f"{db} | subgroup (exploratory) | {name} | n {mask(s.sum())} | dAUC {f3(rr['est'])} ({f3(rr['lo'])} to {f3(rr['hi'])})")
        if d["placebo"].notna().any():
            s = (d["placebo"] == 1).values
            rr = boot_sub(y[s], p1[s], p2[s], 1000, SEED)
            L.append(f"{db} | construct 2, adults 18-44 without a chronic Charlson condition (heterogeneity) | n {mask(s.sum())} | "
                     f"events {mask(y[s].sum())} | dAUC {f3(rr['est'])} ({f3(rr['lo'])} to {f3(rr['hi'])}) | full cohort {f3(r['est'])}")
    for key, rows in pooled.items():
        if len(rows) >= 2:
            p = M.reml_pool([e for _, e, _ in rows], [s for _, _, s in rows])
            L.append(f"US databases pooled ({', '.join(d for d, _, _ in rows)}) | matched-limit {key} | REML {p['est']:.3f} ({p['lo']:.3f} to {p['hi']:.3f})")


def other_outcomes(L, mats):
    fast = dict(n_rep=N_FAST, n_boot=BOOT_FAST)
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        if d["y_home30"].notna().any():
            L.append(line(f"{db} | discharged home alive by day 30", l21(d, db, y="y_home30", **fast)))
        if d["y_1y"].notna().any():
            L.append(line(f"{db} | death by 1 year", l21(d, db, y="y_1y", **fast)))
        L.append(line(f"{db} | testing-intensity premise: testing intensity added to M0 + components", l21(d, db, compare=("m1_noint", "m1"), **fast)))


def construct(L, mats):
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        re_ = l21(d, db, y="y_early", n_rep=N_FAST, n_boot=200, return_preds=True)
        rl_ = l21(d, db, y="y_late", n_rep=N_FAST, n_boot=200, return_preds=True)
        if "preds" in re_ and "preds" in rl_:
            de, ye, e1, e2, _ = re_["preds"]
            dl_, yl, l1, l2, _ = rl_["preds"]
            rng = np.random.default_rng(SEED)
            pos = {p: i for i, p in enumerate(dl_["pid"])}
            diffs = []
            for _ in range(1000):
                s = rng.integers(0, len(de), len(de))
                sl = np.array([pos[p] for p in de["pid"].values[s] if p in pos])
                if ye[s].sum() < 5 or len(sl) < 30 or yl[sl].sum() < 5:
                    continue
                diffs.append((M.wauc(yl[sl], l2[sl]) - M.wauc(yl[sl], l1[sl])) - (M.wauc(ye[s], e2[s]) - M.wauc(ye[s], e1[s])))
            if len(diffs) > 100:
                lo, hi = np.quantile(diffs, [0.025, 0.975])
                L.append(f"{db} | construct 1, time profile: early (by 48 h) against late (48 h to day 30) death | early dAUC "
                         f"{f3(re_['est'])} ({f3(re_['lo'])} to {f3(re_['hi'])}) | late dAUC {f3(rl_['est'])} ({f3(rl_['lo'])} to "
                         f"{f3(rl_['hi'])}) | late minus early {np.mean(diffs):.3f} ({lo:.3f} to {hi:.3f}) | descriptive")
        dd = d[d["y_comp"].notna()].reset_index(drop=True)
        y = dd["y_comp"].astype(int).values
        des = M.Design(**dkw(db)).fit(dd)
        X1, X2 = des.matrix(dd, "m1"), des.matrix(dd, "m2")
        C = C_of("ML" if y.sum() / X2.shape[1] >= 10 else "ridge")
        q1 = M.oof(X1, y, C, 1, 10, SEED)
        real = M.wauc(y, M.oof(X2, y, C, 1, 10, SEED)) - M.wauc(y, q1)
        rng = np.random.default_rng(SEED)
        vals = {t: dd["v_" + t].values for t in T21 if dd["v_" + t].notna().sum() >= 20}
        share = {t: np.nanmean(dd["d_" + t].values) for t in vals}
        ranks = {t: pd.Series(v).rank(pct=True).values for t, v in vals.items()}
        null = []
        for _ in range(N_PLACEBO):
            defs = np.zeros(len(dd))
            meas = np.zeros(len(dd))
            for t, rk in ranks.items():
                p = min(max(share[t], 0.01), 0.99)
                u = rng.uniform(0, 1 - p)
                ok = ~np.isnan(vals[t])
                defs += np.where(ok & (rk >= u) & (rk <= u + p), 1, 0)
                meas += ok
            dd["fi_placebo"] = defs / np.where(meas > 0, meas, np.nan)
            dp = M.Design(**dkw(db, fi="fi_placebo")).fit(dd)
            null.append(M.wauc(y, M.oof(dp.matrix(dd, "m2"), y, C, 1, 10, SEED)) - M.wauc(y, q1))
        p95 = np.quantile(null, 0.95)
        L.append(f"{db} | construct 3, placebo index ({N_PLACEBO} draws, one repeat of 10-fold) | real dAUC {f3(real)} | placebo 95th "
                 f"percentile {f3(p95)} | real above it: {bool(real > p95)} | tests whether the reference-limit definition of a deficit "
                 f"matters (the placebo keeps the equal weights)")


def sensitivity(L, mats):
    fast = dict(n_rep=N_FAST, n_boot=BOOT_FAST)
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        L.append(line(f"{db} | sensitivity: 25-test index (25 components)", l21(aset(m, "n25"), db, fi="fi25", tests=T25, **fast)))
        if m["fi21_own"].notna().any():
            L.append(line(f"{db} | sensitivity: the database's own flags or ranges", l21(aset(m), db, fi="fi21_own", **fast)))
        if m["gcs_motor"].notna().any() and m["gcs_motor"].isna().any():
            L.append(line(f"{db} | sensitivity: complete case for GCS motor", l21(aset(m).dropna(subset=["gcs_motor"]), db, **fast)))
        if db in ("mimiciv", "carevue"):
            L.append(line(f"{db} | secondary: composite in any place", l21(aset(m), db, y="y_comp_any", **fast)))
        if db in US_SPLIT and m["y_comp_pal"].notna().any():
            L.append(line(f"{db} | sensitivity: palliative-care markers added", l21(aset(m), db, y="y_comp_pal", **fast)))
        if db == "nwicu" and "fi21_ptinr" in m:
            L.append(line(f"{db} | sensitivity: PT for INR", l21(aset(m, "n21_ptinr"), db, fi="fi21_ptinr", **fast)))
        if db in ("zjpph", "jinhua"):
            L.append(line(f"{db} | sensitivity: life-support-restricted terminal discharge", l21(aset(m), db, y="y_comp_tdls", **fast)))
        if db == "jinhua" and mats.get("jinhua_i62") is not None:
            L.append(line("jinhua | sensitivity: I62 included", l21(aset(mats["jinhua_i62"]), "jinhua", **fast)))
        if db == "mimiciv":
            for other, absent in ABSENT.items():
                keep = [t for t in T21 if t not in absent]
                L.append(line(f"mimiciv | database-matched development index (as {other})",
                              l21(aset(m, f"n21_matched_{other}"), db, fi=f"fi21_matched_{other}", tests=keep, **fast)))
        L.append(line(f"{db} | sensitivity: testing intensity as distinct draw times (P1)", l21(aset(m), db, inten_kind="draws", **fast)))
        d = aset(m)
        d = d[d["y_comp"].notna()].reset_index(drop=True)
        y = d["y_comp"].astype(int).values
        kw = dkw(db)
        X2 = M.Design(**kw).fit(d).matrix(d, "m2")
        res = M.mi_oof(d, kw, ("m1", "m2"), y, C_of("ML" if y.sum() / X2.shape[1] >= 10 else "ridge"), N_MI_REP, N_MI, SEED)
        if res:
            p1, p2, cols = res
            r = M.deltas(y, p1, p2, BOOT_FAST, SEED)
            L.append(f"{db} | sensitivity: outcome-free multiple imputation of {', '.join(cols)} within each training fold (m {N_MI}, "
                     f"{N_MI_REP} repeats) | AUC M1 {f3(r['auc1'])} M2 {f3(r['auc2'])} | dAUC {f3(r['est'])} ({f3(r['lo'])} to "
                     f"{f3(r['hi'])}) | d mean log-loss {f4(r['dll'])} | {M.reading(r['lo'], r['hi'])}")
        for lst, tests, ncol in (("17", T17, "n17"), ("21", T21, "n21"), ("25", T25, "n25")):
            for minimum in (10, 15, 20):
                for kind in ("first", "worst"):
                    fi = f"fi{lst}" + ("" if kind == "first" else "_worst")
                    r = l21(aset(m, ncol, minimum), db, fi=fi, tests=tests, comp_prefix="v_" if kind == "first" else "w_",
                            n_rep=1, n_boot=200)
                    L.append(line(f"{db} | grid (exploratory) | {lst} tests, minimum {minimum}, {kind} value for index and components", r))


def exploratory(L, mats):
    fast = dict(n_rep=N_FAST, n_boot=BOOT_FAST)
    for db in DBS:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        full = l21(d, db, return_preds=True, **fast)
        if "preds" not in full:
            continue
        dd, y, p1, p2, _ = full["preds"]
        for s in SYSTEMS:
            rs = l21(d, db, fi=f"fi21_no_{s}", return_preds=True, **fast)
            extra = ""
            if "preds" in rs:
                e, lo, hi = M.paired_auc_diff(y, p2, rs["preds"][3], BOOT_FAST, SEED)
                extra = f" | full index minus this index (AUC of M2) {f3(e)} ({f3(lo)} to {f3(hi)})"
            L.append(line(f"{db} | F1 without {s}: M1 + FI-Lab without {s} against M1", rs) + extra)
            L.append(line(f"{db} | F1 without {s}: compression, B + FI-Lab without {s} against M1",
                          l21(d, db, fi=f"fi21_no_{s}", compare=("m1", "bfi"), **fast)))
        if d["sev_score"].notna().any():
            nm = "first-day SOFA" if db == "mimiciv" else "APACHE IVa acute physiology score"
            L.append(line(f"{db} | F2 {nm}: M0 + score + FI-Lab against M0 + score",
                          l21(d, db, compare=("m0", "m0fi"), m0_extra=("score",), **fast)))
            L.append(line(f"{db} | F2 {nm}: M1 + score + FI-Lab against M1 + score", l21(d, db, m0_extra=("score",), **fast)))
        if d["charlson"].notna().any():
            L.append(line(f"{db} | F3 Charlson: M1 + Charlson + FI-Lab against M1 + Charlson", l21(d, db, m0_extra=("charlson",), **fast)))
            L.append(line(f"{db} | F3 Charlson: B + Charlson + FI-Lab against B + Charlson",
                          l21(d, db, compare=("b", "bfi"), m0_extra=("charlson",), **fast)))
        grid, est, lo, hi = M.fi_effect(dd, dkw(db), y, C_of(full["method"]), SEED, n_boot=N_FIB)
        L.append(f"{db} | F5 FI-Lab log-odds in M2 relative to the median, 5th-95th percentiles ({N_FIB} bootstrap refits) | "
                 + " | ".join(f"{g:.3f}: {e:+.3f} ({a:+.3f} to {b:+.3f})" for g, e, a, b in zip(grid, est, lo, hi)))
    for db in US_SPLIT:
        m = mats.get(db)
        if m is None:
            continue
        d = aset(m)
        b = bands(d["fi21"])
        for band in LABELS:
            s = (b == band).values
            n = int(s.sum())
            cells = []
            for day in (2, 7, 14, 30):
                for c, nm in ((2, "withdrawal first"), (1, "death first")):
                    k = int(((d["y_split"] == c) & (d["t_comp"] <= 24 * day) & s).sum())
                    cells.append(f"day {day} {nm} {pct(k, n)}%")
            L.append(f"{db} | F6 cumulative incidence by FI-Lab band | {band} | n {mask(n)} | " + " | ".join(cells))


def secondary_analyses():
    L = ["0 secondary | key secondary, secondary, construct, sensitivity and pre-specified exploratory analyses "
         f"(F1-F7); {N_FAST} repeats and the out-of-fold bootstrap ({BOOT_FAST}) unless a line says otherwise"]
    p2 = os.path.join(OUT, "primary_estimates.json")
    s2 = json.load(open(p2, encoding="utf-8")) if os.path.exists(p2) else {}
    mats = {db: load(db) for db in DBS + ["jinhua_i62"]}
    for section in (key_secondary, transport, representation, split, all_eight, pre_injury, decision, other_outcomes,
                    construct, sensitivity, exploratory):
        L.append(f"== {section.__name__}")
        if section is key_secondary:
            section(L, mats, s2)
        elif section is all_eight:
            section(L, s2)
        else:
            section(L, mats)
    write_lines(os.path.join(OUT, "secondary.txt"), L)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    {"benchmark": run_benchmark, "cohorts": describe_cohorts, "primary": primary_analysis, "secondary": secondary_analyses}[ARGS[0]]()
