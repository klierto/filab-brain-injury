import os
import sys

import numpy as np
import pandas as pd

from common import (ABSENT, CHRONIC, FACTOR, LIMITS, ML_PER_MMOL_CO2, WORK, REF, SICDB_INR_FLOOR, SYSTEMS, T17, T21, T25,
                    ZJPPH_TCO2_ML_DL, ZJPPH_TCO2_RATIO, ZJPPH_TCO2_VALUE, charlson_flags, charlson_score, mask)

H30, H48, H1Y = 720.0, 48.0, 8760.0
AUMC_AGE = {"18-39": 30, "40-49": 45, "50-59": 55, "60-69": 65, "70-79": 75, "80+": 85}
ZJPPH_AGE = {"(18,30]": 24, "(30,40]": 35, "(40,50]": 45, "(50,60]": 55, "(60,70]": 65, "(70,80]": 75, "(80,90]": 85,
             "(90,150]": 92}
DISP = {
    "mimiciv": {"HOME": 0, "HOME HEALTH CARE": 0, "AGAINST ADVICE": 0, "SKILLED NURSING FACILITY": 1, "REHAB": 1,
                "CHRONIC/LONG TERM ACUTE CARE": 1, "PSYCH FACILITY": 1, "ACUTE HOSPITAL": 1, "OTHER FACILITY": 1,
                "ASSISTED LIVING": 1, "HEALTHCARE FACILITY": 1, "HOSPICE": 2, "DIED": 2},
    "carevue": {"HOME": 0, "HOME HEALTH CARE": 0, "HOME WITH HOME IV PROVIDR": 0, "LEFT AGAINST MEDICAL ADVI": 0,
                "SNF": 1, "REHAB/DISTINCT PART HOSP": 1, "LONG TERM CARE HOSPITAL": 1, "DISC-TRAN CANCER/CHLDRN H": 1,
                "DISCH-TRAN TO PSYCH HOSP": 1, "SHORT TERM HOSPITAL": 1, "ICF": 1, "OTHER FACILITY": 1,
                "DISC-TRAN TO FEDERAL HC": 1, "SNF-MEDICAID ONLY CERTIF": 1, "HOSPICE-HOME": 2,
                "HOSPICE-MEDICAL FACILITY": 2, "DEAD/EXPIRED": 2},
    "eicu": {"Home": 0, "Skilled Nursing Facility": 1, "Rehabilitation": 1, "Other Hospital": 1, "Nursing Home": 1,
             "Other External": 1, "Death": 2},
    "nwicu": {"HOME OR SELF CARE": 0, "HOME WITH HOME HEALTH CARE": 0, "HOME WITH OUTPATIENT SERVICES": 0,
              "HOME WITH EQUIPMENT OR O2": 0, "AGAINST MEDICAL ADVICE (AMA) OR ELOPEMENT": 0,
              "LEFT AGAINST MEDICAL ADVICE": 0, "SHELTER": 0, "GROUP HOME": 0,
              "SKILLED NURSING FACILITY OR SUBACUTE REHAB CARE": 1, "ACUTE INPATIENT REHABILITATION": 1,
              "ACUTE CARE HOSPITAL": 1, "LONG-TERM ACUTE CARE HOSPITAL (LTAC)": 1, "NURSING HOME (CUSTODIAL)": 1,
              "SWING BED": 1, "CRITICAL ACCESS HOSPITAL": 1, "VA SYSTEM FACILITY": 1, "EXPIRED": 2,
              "INPATIENT HOSPICE": 2, "HOME WITH HOSPICE": 2, "EXPIRED - HOSPICE": 2},
    "jinhua": {"Doctor's order to leave the hospital": 0, "Doctor's order to transfer hospital": 1,
               "Transfer medical orders to community health service institutions/township health centers": 1,
               "Die": 2, "Leaving the hospital without medical advice": 2},
    "sicdb": {"3129": 0, "3132": 0, "3131": 1, "3133": 1, "3134": 1, "3130": 2},
}
V2_COHORT = ["site", "sev_score", "h_extub", "reint", "h_cmo", "h_hospice", "h_pal"]


def convert(db, labs):
    labs = labs.copy()
    fac = FACTOR[db]
    labs["val"] = labs["val"] * labs["test"].map(lambda t: fac.get(t, 1.0))
    if db == "zjpph":
        item = labs["item"].astype(str)
        tco2 = (labs["test"] == "hco3") & item.str.match(ZJPPH_TCO2_ML_DL)
        sb = pd.to_numeric(item.str.extract(r"\| sb=([0-9.]+)$")[0], errors="coerce")
        by_ratio = sb.notna() & (sb > 0)
        ml_dl = tco2 & np.where(by_ratio, labs["val"] / sb.where(by_ratio) >= ZJPPH_TCO2_RATIO, labs["val"] >= ZJPPH_TCO2_VALUE)
        labs.loc[ml_dl, "val"] = labs.loc[ml_dl, "val"] / ML_PER_MMOL_CO2
    u = labs["unit"].fillna("").astype(str).str.lower()
    crp_dl = (labs["test"] == "crp") & u.str.contains("mg/dl")
    labs.loc[crp_dl, "val"] = labs.loc[crp_dl, "val"] * 10
    alb_gl = (labs["test"] == "alb") & u.str.contains("g/l") & ~u.str.contains("dl") & ~pd.Series([db in ("aumc", "jinhua", "zjpph")] * len(labs), index=labs.index)
    labs.loc[alb_gl, "val"] = labs.loc[alb_gl, "val"] * 0.1
    diff = labs["test"].isin(["lymph", "neut"])
    is_pct = u.str.contains("%") | u.str.contains("percent") | labs["item"].astype(str).str.contains("百分比")
    labs["dkind"] = np.where(diff & is_pct, "pct", np.where(diff, "abs", ""))
    per_ul = diff & ~is_pct & (u.str.contains("#/ul") | (u.str.contains("/ul") & ~u.str.contains("k") & ~u.str.contains("10")))
    labs.loc[per_ul, "val"] = labs.loc[per_ul, "val"] / 1000.0
    lo = labs["test"].map(lambda t: LIMITS.get(t, (-np.inf, np.inf))[0])
    hi = labs["test"].map(lambda t: LIMITS.get(t, (-np.inf, np.inf))[1])
    pct_ok = ~((labs["dkind"] == "pct") & (labs["val"] > 100))
    labs = labs[(labs["val"] >= lo) & (labs["val"] <= hi) & pct_ok & labs["val"].notna()]
    return labs


def ref_bounds(test, sex, dkind=""):
    r = REF[test]
    if isinstance(r, dict) and "pct" in r:
        return r["pct"] if dkind == "pct" else r["abs"]
    if isinstance(r, dict):
        return r.get(sex if sex in ("F", "M") else "M")
    return r


def deficit(test, v, sex, dkind=""):
    lo, hi = ref_bounds(test, sex, dkind)
    return float(v < lo or v > hi)


FLAG_DBS = ("mimiciv", "nwicu", "carevue", "jinhua")


def first_and_worst(labs, sex_of, db=""):
    rows = []
    labs = labs.sort_values(["pid", "test", "tmin", "dkind", "val"], kind="mergesort")
    for (pid, test), g in labs.groupby(["pid", "test"], sort=False):
        sex = sex_of.get(pid, "M")
        t0 = g["tmin"].iloc[0]
        firsts = g[g["tmin"] == t0]
        if firsts["dkind"].nunique() > 1:
            firsts = firsts[firsts["dkind"] == "pct"]
        dk = firsts["dkind"].iloc[0]
        v_first = firsts["val"].mean()
        if test in REF:
            if isinstance(REF[test], dict) and "pct" in REF[test]:
                bounds = [ref_bounds(test, sex, k) for k in g["dkind"]]
                lo, hi = np.array([b[0] for b in bounds]), np.array([b[1] for b in bounds])
            else:
                lo, hi = ref_bounds(test, sex, dk)
            width = np.maximum(hi - lo, 1e-9)
            dist = np.maximum((lo - g["val"]) / width, (g["val"] - hi) / width).clip(lower=0)
            v_worst = g["val"].iloc[int(np.argmax(dist.values))] if dist.max() > 0 else v_first
            dk_w = g["dkind"].iloc[int(np.argmax(dist.values))] if ("dkind" in g and dist.max() > 0) else dk
        else:
            v_worst, dk_w = v_first, dk
        r0 = firsts.iloc[0]
        own = np.nan
        if db in FLAG_DBS:
            if pd.notna(r0.get("ref_lo", np.nan)) and pd.notna(r0.get("ref_hi", np.nan)):
                own = float(r0["val"] < r0["ref_lo"] or r0["val"] > r0["ref_hi"])
            else:
                own = float(str(r0.get("flag", "") or "").strip().lower() in ("abnormal", "l", "h"))
        rows.append((pid, test, v_first, dk, v_worst, dk_w, own))
    return pd.DataFrame(rows, columns=["pid", "test", "v_first", "dk_first", "v_worst", "dk_worst", "own"])


def fi_from(wide_def, wide_meas, tests):
    d = wide_def.reindex(columns=tests).sum(axis=1, min_count=1)
    m = wide_meas.reindex(columns=tests).sum(axis=1)
    return (d / m.where(m > 0)).astype(float), m


def col(c, name):
    return c[name] if name in c else pd.Series(np.nan, index=c.index)


def outcomes(c, db):
    out = pd.DataFrame(index=c.index)
    dih, dany, wl, td = c["h_death_ih"], c["h_death_any"], c["h_wlst"], c["h_termdc"]
    if db in ("aumc", "sicdb"):
        comp_t = dany
        death_for_split = dany
    elif db in ("jinhua", "zjpph"):
        comp_t = pd.concat([dih, td], axis=1).min(axis=1)
        death_for_split = dih
        wl = td
    else:
        comp_t = pd.concat([dih, wl], axis=1).min(axis=1)
        death_for_split = dih
    out["y_comp"] = (comp_t <= H30).astype(int)
    out["t_comp"] = comp_t.where(comp_t <= H30)
    death_first = (death_for_split <= H30) & (wl.isna() | (wl > death_for_split))
    wl_first = (wl <= H30) & (death_for_split.isna() | (death_for_split >= wl))
    out["y_split"] = np.where(death_first, 1, np.where(wl_first, 2, 0))
    if db in ("aumc", "sicdb"):
        out["y_split"] = np.nan
    if db in ("mimiciv", "carevue"):
        any_t = pd.concat([dany, wl], axis=1).min(axis=1)
        out["y_comp_any"] = (any_t <= H30).astype(int)
    else:
        out["y_comp_any"] = np.nan
    early_src = dany if db in ("aumc", "sicdb") else dih
    out["y_early"] = (early_src <= H48).astype(int)
    alive48 = early_src.isna() | (early_src > H48)
    out["y_late"] = np.where(alive48, ((early_src > H48) & (early_src <= H30)).astype(int), np.nan)
    out["y_death30"] = ((dany if db in ("aumc", "sicdb") else dih) <= H30).astype(int)
    if db == "zjpph":
        nc_t = c["h_disch"].where(c["notcured"] == 1)
        out["y_comp_nc"] = (pd.concat([comp_t, nc_t], axis=1).min(axis=1) <= H30).astype(int)
    else:
        out["y_comp_nc"] = np.nan
    if db in ("jinhua", "zjpph"):
        td_ls = td.where(c["td_lifesupport"] == 1)
        out["y_comp_tdls"] = (pd.concat([dih, td_ls], axis=1).min(axis=1) <= H30).astype(int)
    else:
        out["y_comp_tdls"] = np.nan
    disp_map = DISP.get(db)
    if disp_map:
        d = c["disch_loc"].astype(str).map(disp_map)
        d = d.where(~(dih.notna()), 2)
        if db in ("jinhua", "zjpph"):
            d = d.where(~(td.notna()), 2)
        out["disp"] = d
    else:
        out["disp"] = np.nan
    if disp_map and c["h_disch"].notna().any():
        known = out["disp"].notna() & c["h_disch"].notna()
        out["y_home30"] = np.where(known, ((out["disp"] == 0) & (c["h_disch"] <= H30)).astype(float), np.nan)
    else:
        out["y_home30"] = np.nan
    if db in ("mimiciv", "carevue", "aumc", "sicdb"):
        out["d1y_event"] = (dany <= H1Y).astype(int)
        out["d1y_days"] = np.minimum(dany.fillna(H1Y), H1Y) / 24.0
    else:
        out["d1y_event"] = np.nan
        out["d1y_days"] = np.nan
    out["y_1y"] = out["d1y_event"]
    if db in ("mimiciv", "eicu", "carevue") and "h_pal" in c:
        wlp = pd.concat([wl, c["h_pal"]], axis=1).min(axis=1)
        comp_p = pd.concat([dih, wlp], axis=1).min(axis=1)
        out["y_comp_pal"] = (comp_p <= H30).astype(int)
        dfp = (dih <= H30) & (wlp.isna() | (wlp > dih))
        wfp = (wlp <= H30) & (dih.isna() | (dih >= wlp))
        out["y_split_pal"] = np.where(dfp, 1, np.where(wfp, 2, 0))
    else:
        out["y_comp_pal"] = np.nan
        out["y_split_pal"] = np.nan
    if db == "mimiciv" and "h_extub" in c and c["h_extub"].notna().any():
        ext, reint = c["h_extub"], col(c, "reint").fillna(0)
        other = pd.concat([col(c, "h_cmo"), col(c, "h_hospice")], axis=1).min(axis=1)
        wl2 = pd.concat([col(c, "h_cmo"), col(c, "h_hospice"), ext.where(reint == 0)], axis=1).min(axis=1)
        df2 = (dih <= H30) & (wl2.isna() | (wl2 > dih))
        wf2 = (wl2 <= H30) & (dih.isna() | (dih >= wl2))
        out["y_split_noreint"] = np.where(df2, 1, np.where(wf2, 2, 0))
        first = ext.notna() & (ext <= H30) & (other.isna() | (ext <= other))
        out["proxy_first"] = first.astype(int)
        out["proxy_reint"] = (first & (reint == 1)).astype(int)
        out["proxy_cmo"] = (first & col(c, "h_cmo").notna()).astype(int)
        out["proxy_pal"] = (first & col(c, "h_pal").notna()).astype(int)
        rebuilt = pd.concat([col(c, "h_cmo"), col(c, "h_hospice"), ext], axis=1).min(axis=1)
        out["wl_rebuilt_differs"] = ((rebuilt.fillna(-1) - c["h_wlst"].fillna(-1)).abs() > 0.02).astype(int)
    else:
        for k in ("y_split_noreint", "proxy_first", "proxy_reint", "proxy_cmo", "proxy_pal", "wl_rebuilt_differs"):
            out[k] = np.nan
    out["h_wlst"] = wl if db not in ("aumc", "sicdb") else np.nan
    out["h_death_split"] = death_for_split
    out["h_end"] = pd.concat([comp_t, c["h_disch"]], axis=1).min(axis=1).fillna(H30).clip(upper=H30)
    return out


def demographics(c, db):
    c = c.copy()
    if db == "aumc":
        c["age"] = c["age_raw"].map(AUMC_AGE)
        c["sex"] = c["sex_raw"].map({"Man": "M", "Vrouw": "F"})
    elif db == "zjpph":
        c["age"] = c["age_raw"].map(ZJPPH_AGE)
        c["sex"] = c["sex_raw"].map({"Male": "M", "Female": "F"})
    elif db == "jinhua":
        c["sex"] = c["sex_raw"].map({"Male": "M", "Female": "F"})
    elif db == "sicdb":
        c["sex"] = c["sex_raw"].astype(str).map({"735": "M", "736": "F"})
    flags = ["is_arrest", "is_tbi", "is_sah", "is_ich", "is_isch"]
    for f in flags:
        c[f] = c[f].fillna(0).astype(int)
    c["abi_multi"] = (c[flags].sum(axis=1) > 1).astype(int)
    c["abi_type"] = np.select([c[f] == 1 for f in flags], ["arrest", "tbi", "sah", "ich", "isch"], default="other")
    return c


def dx_features(dx, c, db):
    nan = pd.Series(np.nan, index=c.index)
    if dx is None or db not in ("mimiciv", "eicu", "carevue", "nwicu", "jinhua", "zjpph"):
        return nan, nan
    codes = {}
    for pid, code, ver in dx[["pid", "code", "ver"]].itertuples(index=False):
        if code is None:
            continue
        if db == "eicu":
            toks = [t.strip() for t in str(code).split(",") if t.strip()]
            if toks:
                codes.setdefault(pid, []).append((toks[0], 9))
            if len(toks) > 1:
                codes.setdefault(pid, []).append((toks[1], 10))
        else:
            codes.setdefault(pid, []).append((code, int(ver)))
    flags = c["pid"].map(lambda p: charlson_flags(codes.get(p, [])))
    chronic = flags.map(lambda f: bool(f & set(CHRONIC)))
    young = (c["age"] >= 18) & (c["age"] <= 44) if db != "zjpph" else c["age"].isin([24, 35])
    placebo = (young & ~chronic).astype(float)
    has = c["pid"].map(lambda p: p in codes)
    score = pd.Series([float(charlson_score(f)) if h else np.nan for f, h in zip(flags, has)], index=c.index)
    return placebo, score


def pre_injury(pre, db):
    if pre is None or len(pre) == 0:
        return pd.DataFrame(columns=["pid", "fi_pre", "n_pre"])
    p = convert(db, pre.assign(item="", flag=None))
    p = p.sort_values("days_before").groupby(["pid", "test"], as_index=False).first()
    return p


def pre_injury_day(pre, db, sex_of):
    if pre is None or len(pre) == 0:
        return pd.DataFrame(columns=["pid", "fi_pre_day", "n_pre_day"])
    p = convert(db, pre.assign(item="", flag=None))
    p = p[p["test"].isin(T21)].copy()
    p["day"] = np.floor(p["days_before"]).astype(int)
    k = p.groupby(["pid", "day"])["test"].nunique().rename("k").reset_index()
    nmax = k.groupby("pid")["k"].max()
    best = k[k["k"] >= 15].sort_values("day").groupby("pid").first()["day"]
    q = p.merge(best.rename("best").reset_index(), on="pid")
    q = q[q["day"] == q["best"]].sort_values("days_before", ascending=False).groupby(["pid", "test"], as_index=False).first()
    q["def"] = [deficit(t, v, sex_of.get(pid, "M")) for pid, t, v in zip(q["pid"], q["test"], q["val"])]
    fi = q.groupby("pid")["def"].mean()
    out = pd.DataFrame({"n_pre_day": nmax})
    out["fi_pre_day"] = fi
    return out.reset_index().rename(columns={"index": "pid"})


def build_matrix(cohort, labs, dx, pre, db):
    db = "jinhua" if db == "jinhua_i62" else db
    c = demographics(cohort.reset_index(drop=True), db)
    for k in V2_COHORT:
        if k not in c:
            c[k] = np.nan
    sex_of = dict(zip(c["pid"], c["sex"].fillna("M")))
    lv = convert(db, labs)
    fw = first_and_worst(lv, sex_of, db)
    m = c[["pid", "db", "age", "sex", "abi_type", "abi_multi", "is_isch", "is_ich", "is_sah", "is_tbi", "is_arrest", "era",
           "gcs_motor", "sbp_min", "spo2_min", "aline24", "op24", "ct24", "vent24", "vaso24", "n_items", "n_draws",
           "site", "sev_score"]].copy()
    m = pd.concat([m, outcomes(c, db)], axis=1)
    vf = fw.pivot(index="pid", columns="test", values="v_first")
    dk = fw.pivot(index="pid", columns="test", values="dk_first")
    vw = fw.pivot(index="pid", columns="test", values="v_worst")
    dkw = fw.pivot(index="pid", columns="test", values="dk_worst")
    own = fw.pivot(index="pid", columns="test", values="own")
    tests_all = T25 + (["pt"] if "pt" in fw["test"].unique() else [])
    for t in tests_all:
        m["v_" + t] = m["pid"].map(vf[t]) if t in vf else np.nan
        m["w_" + t] = m["pid"].map(vw[t]) if t in vw else np.nan
    meas = pd.DataFrame({t: m["v_" + t].notna().astype(float) for t in tests_all})

    def defs(vals, kinds):
        out = {}
        for t in T25:
            if t not in vals:
                out[t] = pd.Series(np.nan, index=m.index)
                continue
            v = m["pid"].map(vals[t])
            k = m["pid"].map(kinds[t]) if t in kinds else pd.Series("", index=m.index)
            if db == "sicdb" and t == "inr":
                out[t] = pd.Series(np.where(v.notna(), (v > SICDB_INR_FLOOR).astype(float), np.nan), index=m.index)
                continue
            out[t] = pd.Series([deficit(t, a, s, kk) if pd.notna(a) else np.nan
                                for a, s, kk in zip(v, m["sex"].fillna("M"), k.fillna(""))], index=m.index)
        return pd.DataFrame(out)

    d_first = defs(vf, dk)
    d_worst = defs(vw, dkw)
    m["fi21"], m["n21"] = fi_from(d_first, meas, T21)
    m["fi25"], m["n25"] = fi_from(d_first, meas, T25)
    m["fi17"], m["n17"] = fi_from(d_first, meas, T17)
    m["fi21_worst"], _ = fi_from(d_worst, meas, T21)
    m["fi25_worst"], _ = fi_from(d_worst, meas, T25)
    m["fi17_worst"], _ = fi_from(d_worst, meas, T17)
    for s, tl in SYSTEMS.items():
        m[f"fi21_no_{s}"], _ = fi_from(d_first, meas, [t for t in T21 if t not in tl])
    if own.notna().any().any():
        o = pd.DataFrame({t: m["pid"].map(own[t]) if t in own else np.nan for t in T21})
        m["fi21_own"], _ = fi_from(o, meas, T21)
    else:
        m["fi21_own"] = np.nan
    if db == "mimiciv":
        for other, absent in ABSENT.items():
            keep = [t for t in T21 if t not in absent]
            m[f"fi21_matched_{other}"], m[f"n21_matched_{other}"] = fi_from(d_first, meas, keep)
    if db == "nwicu" and "pt" in own:
        dd = d_first.copy()
        dd["inr"] = m["pid"].map(own["pt"])
        mm = meas.copy()
        mm["inr"] = m["v_pt"].notna().astype(float)
        m["fi21_ptinr"], m["n21_ptinr"] = fi_from(dd, mm, T21)
    for t in T25:
        m["d_" + t] = d_first[t]
    pl, ch = dx_features(dx, m, db)
    m["placebo"], m["charlson"] = pl.values, ch.values
    if pre is not None and len(pre):
        p = pre_injury(pre, db)
        pv = p.pivot(index="pid", columns="test", values="val")
        pdef = pd.DataFrame({t: [deficit(t, a, s) if pd.notna(a) else np.nan
                                 for a, s in zip(m["pid"].map(pv[t]) if t in pv else [np.nan] * len(m), m["sex"].fillna("M"))]
                             for t in T21}, index=m.index)
        pmeas = pdef.notna().astype(float)
        m["fi_pre"], m["n_pre"] = fi_from(pdef, pmeas, T21)
        pdd = pre_injury_day(pre, db, sex_of).set_index("pid")
        m["fi_pre_day"] = m["pid"].map(pdd["fi_pre_day"]) if len(pdd) else np.nan
        m["n_pre_day"] = m["pid"].map(pdd["n_pre_day"]).fillna(0) if len(pdd) else 0.0
    else:
        m["fi_pre"], m["n_pre"], m["fi_pre_day"], m["n_pre_day"] = np.nan, np.nan, np.nan, np.nan
    return m


def main(db):
    rd = lambda n: pd.read_parquet(os.path.join(WORK, f"{db}_{n}.parquet")) if os.path.exists(os.path.join(WORK, f"{db}_{n}.parquet")) else None
    cohort, labs, dx, pre, extra = rd("cohort"), rd("labs"), rd("dx"), rd("pre"), rd("labs_extra")
    if extra is not None:
        labs = pd.concat([labs, extra], ignore_index=True)
    m = build_matrix(cohort, labs, dx, pre, db)
    m.to_parquet(os.path.join(WORK, f"{db}_matrix.parquet"), index=False)
    print(f"{db} | matrix | rows {mask(len(m))} | primary set (>=15 of 21) {mask(int((m['n21'] >= 15).sum()))}"
          + (f" | withdrawal times rebuilt differently from the cohort query: {mask(int(m['wl_rebuilt_differs'].sum()))}"
             if db == "mimiciv" and m["wl_rebuilt_differs"].notna().any() else ""))


if __name__ == "__main__":
    for d in (["mimiciv", "eicu", "carevue", "aumc", "nwicu", "sicdb", "jinhua", "zjpph", "jinhua_i62"] if sys.argv[1] == "all" else [sys.argv[1]]):
        main(d)
