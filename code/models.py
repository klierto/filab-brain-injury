import os
import warnings

import numpy as np
import pandas as pd
from joblib import Parallel, delayed
from scipy import optimize, stats
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression, LogisticRegressionCV
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold, StratifiedKFold
from sklearn.preprocessing import StandardScaler

warnings.filterwarnings("ignore")

N_JOBS = int(os.environ.get("FILAB_NJOBS", "4"))
CS_GRID = np.logspace(-4, 2, int(os.environ.get("FILAB_NCS", "13")))
INNER_K = int(os.environ.get("FILAB_INNER", "5"))
HGB = dict(learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=20, l2_regularization=1.0, max_iter=500,
           early_stopping=True, validation_fraction=0.1, n_iter_no_change=20)

M0_SPEC = {
    "mimiciv": ["age", "sex", "abi", "gcs", "vent24", "vaso24"], "eicu": ["age", "sex", "abi", "gcs", "vent24", "vaso24"],
    "carevue": ["age", "sex", "abi", "gcs", "vent24", "vaso24"], "aumc": ["age", "sex", "abi", "gcs", "vent24", "vaso24"],
    "nwicu": ["age", "sex", "abi", "sbp_min", "spo2_min", "vent24", "vaso24"],
    "sicdb": ["age", "sex", "abi", "aline24", "vent24", "vaso24"],
    "jinhua": ["age", "sex", "abi", "vent24", "vaso24", "op24", "ct24"],
    "zjpph": ["age", "sex", "abi", "vent24", "vaso24", "ct24"],
}
TRANSPORT_M0 = ["age", "sex", "abi", "vent24", "vaso24"]
NUMERIC_M0 = ["gcs_motor", "sbp_min", "spo2_min"]
CLIP = {"gcs_motor": (1, 6), "sbp_min": (30, 300), "spo2_min": (30, 100)}


def knots4(x):
    x = np.asarray(x, float)
    x = x[~np.isnan(x)]
    if len(x) < 20:
        return None
    k = np.unique(np.quantile(x, [0.05, 0.35, 0.65, 0.95]))
    return k if len(k) == 4 else None


def rcs(x, knots):
    x = np.asarray(x, float)
    if knots is None:
        return x.reshape(-1, 1)
    t = knots
    k = len(t)
    cols = [x]
    norm = (t[-1] - t[0]) ** 2
    for j in range(k - 2):
        term = (np.maximum(x - t[j], 0) ** 3
                - np.maximum(x - t[k - 2], 0) ** 3 * (t[k - 1] - t[j]) / (t[k - 1] - t[k - 2])
                + np.maximum(x - t[k - 1], 0) ** 3 * (t[k - 2] - t[j]) / (t[k - 1] - t[k - 2])) / norm
        cols.append(term)
    return np.column_stack(cols)


def _ind_ok(miss_share):
    return bool(0.01 <= miss_share <= 0.99)


class Design:

    def __init__(self, db, tests, m0=None, inten=True, fi=None, extra=None, inten_kind="log", comp_prefix="v_",
                 m0_extra=()):
        self.db, self.tests, self.inten, self.fi = db, list(tests), inten, fi
        self.extra = list(extra or [])
        self.m0 = list(m0 if m0 is not None else M0_SPEC[db])
        self.inten_kind, self.comp_prefix, self.m0_extra = inten_kind, comp_prefix, tuple(m0_extra)
        self.state = None

    def _inten_values(self, df):
        if self.inten_kind == "pct":
            return df["n_items"].rank(pct=True).values
        if self.inten_kind == "draws":
            return np.log1p(df["n_draws"].astype(float).values)
        return np.log1p(df["n_items"].astype(float).values)

    def fit(self, df):
        st = {"knots": {}, "med": {}, "ind": {}, "abi_levels": None, "keep_tests": [], "keep_ind": [], "keep_def": []}
        st["knots"]["age"] = knots4(df["age"].values)
        st["med"]["age"] = float(df["age"].median())
        if "gcs" in self.m0:
            st["ind"]["gcs_motor"] = _ind_ok(df["gcs_motor"].isna().mean())
        for v in ("sbp_min", "spo2_min") + (("sev_score",) if "score" in self.m0_extra else ()):
            if v in self.m0 or v == "sev_score":
                x = df[v].astype(float)
                st["knots"][v] = knots4(x.values)
                st["med"][v] = float(x.median()) if x.notna().any() else 0.0
                st["ind"][v] = _ind_ok(x.isna().mean())
        if "charlson" in self.m0_extra:
            st["ind"]["charlson"] = _ind_ok(df["charlson"].isna().mean())
        if "abi" in self.m0:
            lv = df["abi_type"].value_counts()
            st["abi_levels"] = [a for a in lv.index[1:] if lv[a] >= 10]
        for t in self.tests:
            v = df[self.comp_prefix + t]
            if v.notna().sum() >= 20:
                st["keep_tests"].append(t)
                st["med"][t] = float(v.median())
                st["knots"]["c_" + t] = knots4(v.values)
                if _ind_ok(v.isna().mean()):
                    st["keep_ind"].append(t)
                if "d_" + t in df:
                    dd = df["d_" + t].dropna()
                    if len(dd) >= 20 and 10 <= dd.sum() <= len(dd) - 10:
                        st["keep_def"].append(t)
        if self.inten:
            st["knots"]["inten"] = knots4(self._inten_values(df))
        for f in ([self.fi] if self.fi else []) + self.extra:
            x = df[f].astype(float).values
            st["knots"][f] = knots4(x)
            st["med"][f] = float(np.nanmedian(x)) if np.isfinite(x).any() else 0.0
        self.state = st
        return self

    def _num(self, df, v):
        st = self.state
        x = df[v].astype(float)
        cols = [rcs(x.fillna(st["med"][v]).values, st["knots"].get(v))]
        if st["ind"].get(v):
            cols.append(x.isna().astype(float).values.reshape(-1, 1))
        return cols

    def _m0(self, df):
        st = self.state
        cols = []
        if "age" in self.m0:
            cols.append(rcs(df["age"].fillna(st["med"]["age"]).values, st["knots"]["age"]))
        if "sex" in self.m0:
            cols.append((df["sex"] == "F").astype(float).values.reshape(-1, 1))
        if "abi" in self.m0 and st["abi_levels"]:
            cols.append(np.column_stack([(df["abi_type"] == a).astype(float).values for a in st["abi_levels"]]))
            cols.append(df["abi_multi"].astype(float).values.reshape(-1, 1))
        if "gcs" in self.m0:
            g = df["gcs_motor"].round()
            cols.append(np.column_stack([(g <= 2).astype(float), ((g >= 3) & (g <= 4)).astype(float), (g == 5).astype(float)]))
            if st["ind"].get("gcs_motor"):
                cols.append(g.isna().astype(float).values.reshape(-1, 1))
        for v in ("sbp_min", "spo2_min"):
            if v in self.m0:
                cols += self._num(df, v)
        for b in ("vent24", "vaso24", "aline24", "op24", "ct24"):
            if b in self.m0:
                cols.append(df[b].fillna(0).astype(float).values.reshape(-1, 1))
        if "score" in self.m0_extra:
            cols += self._num(df, "sev_score")
        if "charlson" in self.m0_extra:
            c = df["charlson"]
            cols.append(np.column_stack([((c >= 1) & (c <= 2)).astype(float).values, (c >= 3).astype(float).values]))
            if st["ind"].get("charlson"):
                cols.append(c.isna().astype(float).values.reshape(-1, 1))
        return cols

    def _comp(self, df):
        st = self.state
        cols = []
        for t in st["keep_tests"]:
            v = df[self.comp_prefix + t]
            cols.append(rcs(v.fillna(st["med"][t]).values, st["knots"]["c_" + t]))
            if t in st["keep_ind"]:
                cols.append(v.isna().astype(float).values.reshape(-1, 1))
        return cols

    def _miss(self, df):
        return [df[self.comp_prefix + t].isna().astype(float).values.reshape(-1, 1) for t in self.state["keep_ind"]]

    def _defs(self, df):
        return [df["d_" + t].fillna(0).astype(float).values.reshape(-1, 1) for t in self.state["keep_def"]]

    def _inten(self, df):
        return [rcs(self._inten_values(df), self.state["knots"]["inten"])] if self.inten else []

    def _f(self, df, f):
        x = df[f].astype(float).values
        return [rcs(np.where(np.isnan(x), self.state["med"][f], x), self.state["knots"][f])]

    def matrix(self, df, part="m2"):
        cols = self._m0(df)
        fi = self._f(df, self.fi) if self.fi else []
        if part == "m0":
            pass
        elif part == "m0fi":
            cols += fi
        elif part == "b":
            cols += self._inten(df)
        elif part == "bfi":
            cols += self._inten(df) + fi
        elif part == "bi":
            cols += self._inten(df) + self._defs(df) + self._miss(df)
        elif part == "m1":
            cols += self._comp(df) + self._inten(df)
        elif part == "m1_noint":
            cols += self._comp(df)
        elif part == "m1i":
            cols += self._comp(df) + self._inten(df) + self._defs(df)
        elif part == "m2":
            cols += self._comp(df) + self._inten(df) + fi
            for e in self.extra:
                cols += self._f(df, e)
        elif part == "m2i":
            cols += self._comp(df) + self._inten(df) + self._defs(df) + fi
        else:
            raise ValueError(part)
        return np.column_stack(cols).astype(float)


def fit_predict(Xtr, ytr, Xte, C, seed=0, sample_weight=None):
    sc = StandardScaler().fit(Xtr)
    keep = sc.scale_ > 0
    A, B = sc.transform(Xtr)[:, keep], sc.transform(Xte)[:, keep]
    if C == "tune":
        m = LogisticRegressionCV(Cs=CS_GRID, cv=StratifiedKFold(INNER_K, shuffle=True, random_state=seed),
                                 scoring="neg_log_loss", penalty="l2", solver="lbfgs", max_iter=5000)
    elif C is None:
        m = LogisticRegression(penalty=None, solver="lbfgs", max_iter=5000)
    else:
        m = LogisticRegression(penalty="l2", C=C, solver="lbfgs", max_iter=5000)
    m.fit(A, ytr, sample_weight=sample_weight)
    p = m.predict_proba(B)
    return p[:, 1] if p.shape[1] == 2 else p


def hgb_fit_predict(Xtr, ytr, Xte, seed=0):
    m = HistGradientBoostingClassifier(random_state=seed, **HGB).fit(Xtr, ytr)
    return m.predict_proba(Xte)[:, 1]


def _task(X, y, tr, te, C, seed, sw, learner):
    if learner == "hgb":
        return te, hgb_fit_predict(X[tr], y[tr], X[te], seed)
    return te, fit_predict(X[tr], y[tr], X[te], C, seed, None if sw is None else sw[tr])


def oof(X, y, C, n_rep, n_fold, seed, sample_weight=None, groups=None, learner="logit"):
    y = np.asarray(y)
    n = len(y)
    classes = np.unique(y)
    tasks = []
    for r in range(n_rep):
        if groups is None:
            splits = StratifiedKFold(n_fold, shuffle=True, random_state=seed + r).split(np.zeros(n), y)
        else:
            splits = StratifiedGroupKFold(n_fold, shuffle=True, random_state=seed + r).split(np.zeros(n), y, groups)
        tasks += [(tr, te, seed + r) for tr, te in splits]
    res = Parallel(n_jobs=N_JOBS)(delayed(_task)(X, y, tr, te, C, s, sample_weight, learner) for tr, te, s in tasks)
    acc = np.zeros((n, len(classes))) if len(classes) > 2 else np.zeros(n)
    for te, p in res:
        acc[te] += p
    out = acc / n_rep
    return out


def loglik(y, p):
    p = np.clip(p, 1e-12, 1 - 1e-12)
    return float(np.sum(y * np.log(p) + (1 - y) * np.log(1 - p)))


def logloss(y, p):
    return -loglik(y, p) / len(y)


def scaled_brier(y, p):
    b = np.mean((p - y) ** 2)
    b0 = np.mean((y.mean() - y) ** 2)
    return 1 - b / b0


def wauc(y, p, w=None):
    return roc_auc_score(y, p, sample_weight=w)


def _three(y, p1, p2):
    return np.array([wauc(y, p2) - wauc(y, p1), logloss(y, p1) - logloss(y, p2), scaled_brier(y, p2) - scaled_brier(y, p1)])


def _summ(est, bs, label):
    sd = bs.std(axis=0, ddof=1)
    q = np.quantile(bs, [0.025, 0.975], axis=0)
    return {"est": float(est[0]), "se": float(sd[0]), "lo": float(q[0, 0]), "hi": float(q[1, 0]),
            "dll": float(est[1]), "dll_lo": float(q[0, 1]), "dll_hi": float(q[1, 1]),
            "dsb": float(est[2]), "dsb_lo": float(q[0, 2]), "dsb_hi": float(q[1, 2]), "interval": label}


def deltas(y, p1, p2, n_boot, seed):
    rng = np.random.default_rng(seed)
    y = np.asarray(y)
    i1, i0 = np.where(y == 1)[0], np.where(y == 0)[0]
    bs = np.empty((n_boot, 3))
    for b in range(n_boot):
        s = np.concatenate([rng.choice(i1, len(i1)), rng.choice(i0, len(i0))])
        bs[b] = _three(y[s], p1[s], p2[s])
    out = _summ(_three(y, p1, p2), bs, "out-of-fold bootstrap")
    out.update(auc1=wauc(y, p1), auc2=wauc(y, p2))
    return out


def deltas_cluster(y, p1, p2, groups, n_boot, seed):
    rng = np.random.default_rng(seed)
    y = np.asarray(y)
    g = pd.Series(np.arange(len(y))).groupby(np.asarray(groups)).apply(lambda s: s.values)
    keys = list(g.index)
    bs = []
    for _ in range(n_boot):
        s = np.concatenate([g[k] for k in rng.choice(keys, len(keys))])
        if 0 < y[s].sum() < len(s):
            bs.append(_three(y[s], p1[s], p2[s]))
    out = _summ(_three(y, p1, p2), np.array(bs), "hospital bootstrap of out-of-fold predictions")
    out.update(auc1=wauc(y, p1), auc2=wauc(y, p2))
    return out


def paired_auc_diff(y, pa, pb, n_boot, seed):
    rng = np.random.default_rng(seed)
    y = np.asarray(y)
    i1, i0 = np.where(y == 1)[0], np.where(y == 0)[0]
    bs = np.empty(n_boot)
    for b in range(n_boot):
        s = np.concatenate([rng.choice(i1, len(i1)), rng.choice(i0, len(i0))])
        bs[b] = wauc(y[s], pa[s]) - wauc(y[s], pb[s])
    return float(wauc(y, pa) - wauc(y, pb)), float(np.quantile(bs, 0.025)), float(np.quantile(bs, 0.975))


def boot_procedure(d, design_kwargs, compare, y, C, n_boot, seed, n_fold=10):
    rng = np.random.default_rng(seed)
    y = np.asarray(y)
    i1, i0 = np.where(y == 1)[0], np.where(y == 0)[0]
    vals = []
    for b in range(n_boot):
        s = np.concatenate([rng.choice(i1, len(i1)), rng.choice(i0, len(i0))])
        dd = d.iloc[s].reset_index(drop=True)
        des = Design(**design_kwargs).fit(dd)
        X1, X2 = des.matrix(dd, compare[0]), des.matrix(dd, compare[1])
        yb = y[s]
        q1 = oof(X1, yb, C, 1, n_fold, seed + b, groups=s)
        q2 = oof(X2, yb, C, 1, n_fold, seed + b, groups=s)
        vals.append(_three(yb, q1, q2))
    v = np.array(vals)
    sd = v.std(axis=0, ddof=1)
    q = np.quantile(v, [0.025, 0.975], axis=0)
    return {"n": n_boot, "se": float(sd[0]), "lo_pct": float(q[0, 0]), "hi_pct": float(q[1, 0]),
            "dll_se": float(sd[1]), "dsb_se": float(sd[2])}


def lr_test(X1, X2, y):
    ll = []
    for X in (X1, X2):
        sc = StandardScaler().fit(X)
        keep = sc.scale_ > 0
        m = LogisticRegression(penalty=None, solver="lbfgs", max_iter=5000).fit(sc.transform(X)[:, keep], y)
        ll.append(loglik(y, m.predict_proba(sc.transform(X)[:, keep])[:, 1]))
    df = X2.shape[1] - X1.shape[1]
    stat = 2 * (ll[1] - ll[0])
    return stat, df, float(stats.chi2.sf(max(stat, 0), df)) if df > 0 else float("nan")


def logit(p):
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


def calib_summary(y, p):
    import statsmodels.api as sm
    y = np.asarray(y)
    lp = logit(p)
    slope = LogisticRegression(penalty=None, max_iter=5000).fit(lp.reshape(-1, 1), y).coef_[0][0]
    itc = sm.GLM(y, np.ones((len(y), 1)), family=sm.families.Binomial(), offset=lp).fit().params[0]
    k = knots4(lp)
    fit = LogisticRegression(penalty=None, max_iter=5000).fit(rcs(lp, k), y)
    smooth = fit.predict_proba(rcs(lp, k))[:, 1]
    qs = np.quantile(np.asarray(p, float), np.linspace(0.05, 0.95, 10))
    curve = fit.predict_proba(rcs(logit(qs), k))[:, 1]
    return {"itc": float(itc), "slope": float(slope), "oe": float(y.sum() / np.sum(p)),
            "ici": float(np.mean(np.abs(smooth - p))), "curve": list(zip(qs.tolist(), curve.tolist()))}


def recal_oof(y, p, seed, n_fold=10):
    y = np.asarray(y)
    lp = logit(p).reshape(-1, 1)
    out = np.zeros(len(y))
    for tr, te in StratifiedKFold(n_fold, shuffle=True, random_state=seed).split(lp, y):
        out[te] = LogisticRegression(penalty=None, max_iter=5000).fit(lp[tr], y[tr]).predict_proba(lp[te])[:, 1]
    return out


def impute_fold(dtr, dte, cols, tests, seed, comp_prefix="v_"):
    from sklearn.experimental import enable_iterative_imputer
    from sklearn.impute import IterativeImputer
    keep = [t for t in tests if dtr[comp_prefix + t].notna().sum() >= 20]
    med = {t: float(dtr[comp_prefix + t].median()) for t in keep}
    agemed = float(dtr["age"].median())

    def frame(df):
        X = pd.DataFrame({"age": df["age"].fillna(agemed).values, "sexF": (df["sex"] == "F").astype(float).values,
                          "vent24": df["vent24"].fillna(0).astype(float).values,
                          "vaso24": df["vaso24"].fillna(0).astype(float).values,
                          "linten": np.log1p(df["n_items"].astype(float).values)})
        for a in ("is_isch", "is_ich", "is_sah", "is_tbi", "is_arrest"):
            X[a] = df[a].fillna(0).astype(float).values
        for t in keep:
            v = df[comp_prefix + t]
            X["c_" + t] = v.fillna(med[t]).values
            X["m_" + t] = v.isna().astype(float).values
        for c in cols:
            X[c] = df[c].astype(float).values
        return X

    A, B = frame(dtr), frame(dte)
    imp = IterativeImputer(max_iter=10, sample_posterior=True, random_state=seed, skip_complete=True,
                           keep_empty_features=True).fit(A.values)
    a, b = imp.transform(A.values), imp.transform(B.values)
    out_tr, out_te = dtr.copy(), dte.copy()
    for c in cols:
        j = list(A.columns).index(c)
        lo, hi = CLIP[c]
        va, vb = np.clip(a[:, j], lo, hi), np.clip(b[:, j], lo, hi)
        if c == "gcs_motor":
            va, vb = np.round(va), np.round(vb)
        out_tr[c], out_te[c] = va, vb
    return out_tr, out_te


def mi_oof(d, design_kwargs, compare, y, C, n_rep, m, seed):
    cols = [c for c in NUMERIC_M0 if c in d and d[c].isna().sum() >= 20 and d[c].notna().sum() >= 20]
    if not cols:
        return None
    n = len(y)
    p1, p2 = np.zeros(n), np.zeros(n)
    for r in range(n_rep):
        for tr, te in StratifiedKFold(10, shuffle=True, random_state=seed + r).split(np.zeros(n), y):
            a1, a2 = [], []
            for k in range(m):
                dtr, dte = impute_fold(d.iloc[tr], d.iloc[te], cols, design_kwargs["tests"], seed + 1000 * r + k,
                                       design_kwargs.get("comp_prefix", "v_"))
                des = Design(**design_kwargs).fit(dtr)
                a1.append(fit_predict(des.matrix(dtr, compare[0]), y[tr], des.matrix(dte, compare[0]), C, seed + r))
                a2.append(fit_predict(des.matrix(dtr, compare[1]), y[tr], des.matrix(dte, compare[1]), C, seed + r))
            p1[te] += np.mean(a1, axis=0)
            p2[te] += np.mean(a2, axis=0)
    return p1 / n_rep, p2 / n_rep, cols


def fi_effect(d, design_kwargs, y, C, seed, n_boot=200, n_grid=15):
    des = Design(**design_kwargs).fit(d)
    X = des.matrix(d, "m2")
    f = design_kwargs["fi"]
    k = des.state["knots"][f]
    kf = rcs(np.array([0.5]), k).shape[1]
    x = d[f].astype(float).values
    grid = np.quantile(x[~np.isnan(x)], np.linspace(0.05, 0.95, n_grid))
    med = float(np.nanmedian(x))
    G = rcs(grid, k) - rcs(np.array([med]), k)
    y = np.asarray(y)
    Cfix = None
    if C == "tune":
        sc = StandardScaler().fit(X)
        keep = sc.scale_ > 0
        cv = LogisticRegressionCV(Cs=CS_GRID, cv=StratifiedKFold(INNER_K, shuffle=True, random_state=seed),
                                  scoring="neg_log_loss", max_iter=5000).fit(sc.transform(X)[:, keep], y)
        Cfix = float(cv.C_[0])

    def coef(Xs, ys):
        sc = StandardScaler().fit(Xs)
        keep = sc.scale_ > 0
        mdl = LogisticRegression(penalty=None if Cfix is None else "l2", C=1.0 if Cfix is None else Cfix, max_iter=5000)
        mdl.fit(sc.transform(Xs)[:, keep], ys)
        beta = np.zeros(Xs.shape[1])
        beta[keep] = mdl.coef_[0] / sc.scale_[keep]
        return beta[-kf:]

    est = G @ coef(X, y)
    rng = np.random.default_rng(seed)
    i1, i0 = np.where(y == 1)[0], np.where(y == 0)[0]
    boots = []
    for _ in range(n_boot):
        s = np.concatenate([rng.choice(i1, len(i1)), rng.choice(i0, len(i0))])
        boots.append(G @ coef(X[s], y[s]))
    boots = np.array(boots)
    return grid, est, np.quantile(boots, 0.025, axis=0), np.quantile(boots, 0.975, axis=0)


def reml_pool(est, se):
    est, v = np.asarray(est, float), np.asarray(se, float) ** 2
    k = len(est)

    def nll(tau2):
        w = 1 / (v + tau2)
        mu = np.sum(w * est) / np.sum(w)
        return 0.5 * (np.sum(np.log(v + tau2)) + np.log(np.sum(w)) + np.sum(w * (est - mu) ** 2))

    tau2 = optimize.minimize_scalar(nll, bounds=(0, max(10 * np.var(est) + 1e-8, 1e-6)), method="bounded").x if k > 1 else 0.0
    w = 1 / (v + tau2)
    mu = float(np.sum(w * est) / np.sum(w))
    se_mu = float(np.sqrt(1 / np.sum(w)))
    out = {"k": k, "est": mu, "se": se_mu, "lo": mu - 1.96 * se_mu, "hi": mu + 1.96 * se_mu, "tau2": float(tau2)}
    wf = 1 / v
    mf = float(np.sum(wf * est) / np.sum(wf))
    out.update({"fe_est": mf, "fe_lo": mf - 1.96 * np.sqrt(1 / np.sum(wf)), "fe_hi": mf + 1.96 * np.sqrt(1 / np.sum(wf))})
    if k > 1:
        q = np.sum(w * (est - mu) ** 2) / (k - 1)
        s = np.sqrt(q / np.sum(w))
        tq = stats.t.ppf(0.975, k - 1)
        out.update({"hksj_lo": mu - tq * s, "hksj_hi": mu + tq * s})
        qcoch = float(np.sum(wf * (est - mf) ** 2))
        out["I2"] = max(0.0, (qcoch - (k - 1)) / qcoch) if qcoch > 0 else 0.0
    if k > 2:
        tp = stats.t.ppf(0.975, k - 2)
        out.update({"pi_lo": mu - tp * np.sqrt(tau2 + se_mu ** 2), "pi_hi": mu + tp * np.sqrt(tau2 + se_mu ** 2)})
    return out


def direction_shown(ref_lo, ref_hi, per_db):
    if ref_lo > 0:
        sign = 1
    elif ref_hi < 0:
        sign = -1
    else:
        return "not shown (reference interval holds 0)"
    same = sum(1 for e, lo, hi in per_db if np.sign(e) == sign)
    against = sum(1 for e, lo, hi in per_db if (sign == 1 and hi < 0) or (sign == -1 and lo > 0))
    if same > len(per_db) / 2 and against == 0:
        return f"shown ({'gain' if sign == 1 else 'loss'}; {same} of {len(per_db)} databases the same way)"
    return f"reference beyond chance but not replicated ({same} of {len(per_db)} same way; {against} beyond chance against)"


def reading(lo, hi, mcid=0.01):
    if lo > 0:
        return "gain shown" + (" (smaller than the MCID of 0.01)" if hi < mcid else "")
    if hi < 0:
        return "loss shown"
    if hi < mcid:
        return "precise null (upper limit below the MCID of 0.01)"
    return "insufficient evidence (interval holds 0 and 0.01)"


def net_benefit(y, p, thresholds):
    y = np.asarray(y)
    n = len(y)
    out = []
    for pt in thresholds:
        flag = p >= pt
        tp = np.sum(flag & (y == 1))
        fp = np.sum(flag & (y == 0))
        out.append(tp / n - fp / n * pt / (1 - pt))
    return np.array(out)


def wilson(k, n, z=1.96):
    if n == 0:
        return np.nan, np.nan
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h
