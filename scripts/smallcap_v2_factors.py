"""PDF V2 factor engine; input histories must be independently validated.
No vendor ratio substitutions. No publication of unverified official lists.
Dates use YYYYMMDD; monthly series use a contiguous pandas PeriodIndex.
"""
import numpy as np
import pandas as pd
from scipy.optimize import linprog

FIVE = ["D", "V", "H", "L", "J"]
REQUIRED = ["M1","M2","M3","Q1","Q2","Q3","G1","G2","V1","V2","V3","D"]
FALLBACK = np.array([.2375,.2375,.2375,.2375,.05])

def split_market(frame):
    """One row per historically listed, unified security; MC in yuan."""
    if frame.code.duplicated().any():
        raise ValueError("Duplicate security identity")
    f = frame.copy()
    f["MC"] = pd.to_numeric(f.MC, errors="coerce").where(lambda x: np.isfinite(x)&(x>0))
    f = f.sort_values(["MC","code"], na_position="last")
    # Author §2.2: N includes only listed securities with a known positive cap.
    # Preserve excluded rows for missing-cap diagnostics, not for percentiles.
    n = int(f.MC.notna().sum())
    f["size_group"] = "missing_cap"
    f.iloc[:n, f.columns.get_loc("size_group")] = "large"
    f.iloc[:(n+50)//100, f.columns.get_loc("size_group")] = "micro"
    f.iloc[(n+50)//100:n//2, f.columns.get_loc("size_group")] = "small"
    return f

def pct(x):
    return x.rank(method="average", pct=True)

def candidate_scores(pool):
    """pool is the small group before all financial filters."""
    f = pool.replace([np.inf,-np.inf],np.nan).sort_values("code").copy()
    f = f.dropna(subset=REQUIRED)
    f = f[(f[["V1","V2","V3","MC"]]>0).all(axis=1)].copy()
    f["MOM"] = pct(f[["M1","M2","M3"]].apply(pct).mean(axis=1))
    f["D"] = pct(f.D)
    # Guide 7.4 (pp. 8-9): preserve every nested percentile layer on S0.
    f["V"] = pct(f[["V1","V2","V3"]].apply(pct).mean(axis=1))
    f["Q"] = pct(f[["Q1","Q2","Q3"]].apply(pct).mean(axis=1))
    f["G"] = pct(f[["G1","G2"]].apply(pct).mean(axis=1))
    f["H"] = pct((f.Q+f.G)/2)
    f["L"] = pct(f.Lraw).fillna(.5)
    f["J"] = pct(f.Jraw).fillna(.5)
    bad_mom = f.sort_values(["MOM","code"]).head(len(f)//5).index
    f["bad_mom"] = f.index.isin(bad_mom)
    f["bad_sync"] = f.BADsync.fillna(False).astype(bool)
    c = f.loc[~(f.bad_mom|f.bad_sync)].copy()
    c["S"] = .5
    for _,g in c.groupby("industry"):
        if len(g)>=5:
            c.loc[g.index,"S"] = g.MC.rank(ascending=False,method="average",pct=True)
    audit = dict(complete=len(f),badMomentum=int(f.bad_mom.sum()),badSync=int(f.bad_sync.sum()),
                 overlap=int((f.bad_mom&f.bad_sync).sum()),candidates=len(c))
    return c,f,audit

def low_vol(returns):
    if len(returns)<252:
        return pd.Series(np.nan,index=returns.columns)
    r=returns.tail(252).replace([np.inf,-np.inf],np.nan)
    return (-r.std(ddof=1)*np.sqrt(252)).where((r.count()>=202)&(r.tail(5).count()>=1))

def monthly_returns(daily):
    return (1+daily).groupby(pd.PeriodIndex(pd.to_datetime(daily.index,format="%Y%m%d"),freq="M")).prod(min_count=1)-1

def explanation(previous_members, month_returns):
    """Previous month's full non-micro membership, not candidate membership."""
    f=previous_members.set_index("code").join(month_returns.rename("R"),how="inner")
    f=f[f.size_group.isin(["small","large"])&np.isfinite(f.R)].copy()
    mkt=f.R.mean()
    smb=f.loc[f.size_group=="small","R"].mean()-f.loc[f.size_group=="large","R"].mean()
    g=f.groupby("industry").R
    n=g.transform("count")
    ind=((g.transform("sum")-f.R)/(n-1)-mkt).where(n>=6)
    return mkt,smb,ind

def residual_momentum(history, signal_month):
    """Columns R,MKT,SMB,IND; monthly PeriodIndex. Refit every signal."""
    t=pd.Period(signal_month,freq="M")
    h=history.reindex(pd.period_range(t-35,t,freq="M")).replace([np.inf,-np.inf],np.nan)
    ans=np.nan
    for cols in (["MKT","SMB"],["MKT","SMB","IND"]):
        g=h[["R"]+cols].dropna()
        if len(g)<24: continue
        X=np.column_stack([np.ones(len(g)),g[cols].to_numpy()])
        gram=X.T@X
        if np.linalg.matrix_rank(gram)!=X.shape[1]: continue
        y=g.R.to_numpy()
        e=pd.Series(y-X@np.linalg.pinv(gram)@X.T@y,index=g.index)
        tail=e.loc[e.index>=t-5]
        if len(tail)>=4: ans=float(tail.mean())
    return ans

def monthly_ic(candidates, labels):
    f=candidates.set_index("code")[FIVE].join(labels.rename("Y")).replace([np.inf,-np.inf],np.nan).dropna(subset=["Y"])
    if len(f)<30: return pd.Series(np.nan,index=FIVE)
    return f.rank(method="average").corr()["Y"].reindex(FIVE)

def holding_labels(daily_returns, execution, end, delistings):
    """Returns label excludes execution day; delistings maps code to date."""
    r=daily_returns.loc[(daily_returns.index>execution)&(daily_returns.index<=end)]
    y=(1+r).prod(min_count=1)-1
    for code,day in delistings.items():
        if execution<day<=end: y.loc[code]=-1.
    return y

def dynamic_weights(ic, signal_month):
    t=pd.Period(signal_month,freq="M")
    I=ic.reindex(index=pd.period_range(t-11,t,freq="M"),columns=FIVE).to_numpy(dtype=float)
    fallback=not np.isfinite(I).all()
    if fallback:
        w=FALLBACK.copy()
    else:
        A=np.column_stack([-I,np.ones(12),-np.eye(12)])
        result=linprog(np.r_[np.zeros(5),-1,np.ones(12)/3],A_ub=A,b_ub=np.zeros(12),
                       A_eq=[np.r_[np.ones(5),np.zeros(13)]],b_eq=[1],
                       bounds=[(0,1)]*5+[(None,None)]+[(0,None)]*12,method="highs")
        if not result.success: raise RuntimeError(result.message)
        w=result.x[:5]
    z=I@w
    return w,dict(fallback=fallback,IC=I.tolist(),weightedIC=z.tolist(),
                  objective=float(np.sort(z)[:3].mean()) if not fallback else None,
                  internalWeights=dict(zip(FIVE,w)),finalWeights=dict(zip(FIVE,w*5/6)),sizeWeight=1/6,
                  solver="scipy.optimize.linprog(method=highs)")

def select(candidates, weights):
    if len(candidates)<20: raise ValueError("V2 requires at least 20 candidates")
    w=np.asarray(weights,dtype=float)
    if w.shape!=(5,) or not np.isfinite(w).all() or min(w)<-1e-10 or not np.isclose(w.sum(),1):
        raise ValueError("Invalid V2 weights")
    c=candidates.copy()
    c["score"]=c.S/6+5/6*(c[FIVE].to_numpy()@w)
    return c.sort_values(["score","code"],ascending=[False,True]).head(20)
