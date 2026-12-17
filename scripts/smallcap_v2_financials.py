"""PDF V2 financial reconstruction on normalized consolidated cumulative reports.
Input tables: income(NI,REV,TR,COST), balance(ASSET,EQUITY), cash(OCF),
extra(EX). Each has period, ann_date, and (except extra) f_ann_date.
Caller must validate security mapping, units, vendor report types and provenance.
"""
import numpy as np
import pandas as pd

def versions(rows, signal, latest=False, extra=False):
    f=rows.copy()
    if f.empty: return {}
    f["period"]=pd.to_datetime(f.period,format="%Y%m%d",errors="coerce")
    a=pd.to_datetime(f.ann_date,format="%Y%m%d",errors="coerce")
    if extra: d=a
    else:
        b=pd.to_datetime(f.f_ann_date,format="%Y%m%d",errors="coerce")
        d=pd.concat([a,b],axis=1).max(axis=1).where(b.notna())
    s=pd.Timestamp(signal)
    f["disclosed"]=d
    f=f[f.period.dt.is_quarter_end&(d>=f.period)&(d<s)]
    if latest: f=f[f.period>=s-pd.DateOffset(years=3)]
    elif not extra and "report_type" in f: f=f[f.report_type.isin(["1","5"])]
    keys=[x for x in ("NI","REV","TR","COST","ASSET","EQUITY","OCF","EX") if x in f]
    out={}
    for p,g in f.groupby("period"):
        when=g.disclosed.max() if latest else g.disclosed.min()
        h=g[g.disclosed==when]
        row={}
        for k in keys:
            v=pd.to_numeric(h[k],errors="coerce")
            row[k]=float(v.iloc[0]) if v.notna().all() and np.isfinite(v).all() and v.nunique()==1 else np.nan
        out[p.to_period("Q")]=row
    return out

def financial_features(tables, signal, MC):
    s=pd.Timestamp(signal)
    def build(latest):
        return {k:versions(v,s,latest,k=="extra") for k,v in tables.items()}
    early,late=build(False),build(True)
    def anchor(v):
        eligible=[q for q in v if q.end_time.normalize()>=s-pd.DateOffset(years=1)]
        return max(eligible) if eligible else None
    q=anchor(early["income"])
    qi=anchor(late["income"])
    qb=anchor(late["balance"])
    def val(v,k,p):
        if p is None: return np.nan
        if k=="AP": return val(v,"NI",p)-val(v,"EX",p)
        table={"NI":"income","REV":"income","TR":"income","COST":"income",
               "ASSET":"balance","EQUITY":"balance","OCF":"cash","EX":"extra"}[k]
        return v[table].get(p,{}).get(k,np.nan)
    def sq(v,k,p):
        if p is None: return np.nan
        return val(v,k,p) if p.quarter==1 else val(v,k,p)-val(v,k,p-1)
    def ttm(v,k,p):
        if p is None: return np.nan
        return val(v,k,p) if p.quarter==4 else val(v,k,p)+val(v,k,p-p.quarter)-val(v,k,p-4)
    def ratio(a,b): return a/b if np.isfinite(b) and b>0 else np.nan
    def avg(k,p):
        a,b=val(early,k,p),val(early,k,p-4)
        return (a+b)/2 if a>0 and b>0 else np.nan
    result={k:np.nan for k in ("M1","M2","M3","Q1","Q2","Q3","G1","G2")}
    result.update(V1=ratio(ttm(late,"NI",qi),MC),V2=ratio(val(late,"EQUITY",qb),MC),
                  V3=ratio(ttm(late,"TR",qi),MC),BADsync=False)
    for k in ("V1","V2","V3"):
        if not result[k]>0: result[k]=np.nan
    if q is None: return result
    def delta(p): return sq(early,"AP",p)-sq(early,"AP",p-4)
    def gm(p,quarterly):
        get=sq if quarterly else val
        rev=get(early,"REV",p)
        return ratio(rev-get(early,"COST",p),rev)
    def roe(p,deducted):
        return ratio(ttm(early,"AP" if deducted else "NI",p),
                     avg("EQUITY",p) if deducted else val(early,"EQUITY",p))
    old=val(early,"ASSET",q-4)
    assets=avg("ASSET",q)
    result.update(M1=ratio(delta(q)-delta(q-1),old),M2=gm(q,True)-gm(q-4,True),
                  M3=roe(q,True)-roe(q-1,True),Q1=roe(q,True),
                  Q2=ratio(ttm(early,"REV",q)-ttm(early,"COST",q),assets),
                  Q3=ratio(ttm(early,"OCF",q),assets),G1=ratio(delta(q),old),
                  G2=ratio(ttm(early,"TR",q),ttm(early,"TR",q-4))-1,
                  BADsync=bool(gm(q,False)<gm(q-1,False) and roe(q,False)<roe(q-1,False)
                               and roe(q-1,False)<roe(q-2,False)))
    return result

def dividend_yield(events, signal, MC, coverage_verified, *, author_baseline=False):
    """Input events already normalized to implemented cash events in yuan.
    Columns: period, ex_date, imp_ann_date, cash_total, record_date,pay_date.
    No-event zero only with independently verified event coverage.
    """
    if not coverage_verified or not np.isfinite(MC) or MC<=0: return np.nan
    s=pd.Timestamp(signal)
    if events.empty: return 0.
    f=events.copy()
    f["ex_date"]=pd.to_datetime(f.ex_date,format="%Y%m%d",errors="coerce")
    if f.ex_date.isna().any(): return np.nan
    f=f[(f.ex_date>s-pd.DateOffset(years=1))&(f.ex_date<=s)]
    if f.period.isna().any(): return np.nan
    total=0.
    for _,g in f.groupby(["period","ex_date"]):
        a=pd.to_datetime(g.imp_ann_date,format="%Y%m%d",errors="coerce")
        if a.isna().any() or a.max()>s: return np.nan
        if g["cash_total"].isna().any() or g["cash_total"].nunique()!=1: return np.nan
        for k in ("record_date","pay_date"):
            # §6.1: known conflicting terms invalidate the event. A missing optional
            # date is not itself a missing cash amount or implementation announcement.
            if author_baseline:
                if g[k].dropna().nunique()>1: return np.nan
            elif g[k].isna().any() or g[k].nunique()!=1: return np.nan
        if author_baseline:
            for k in ("cash_per_share","base_shares"):
                if k in g and (g[k].isna().any() or g[k].nunique()!=1): return np.nan
        cash=float(g.cash_total.iloc[0])
        if not np.isfinite(cash) or cash<0: return np.nan
        total+=cash
    return total/MC
