"""Financial point-in-time adapter for the 2026-12-21 size-combo guide (pp.2-4).
Uses actual archived disclosure rows; never imports the old residual-momentum rule.
"""
from functools import lru_cache
import json
import numpy as np
import pandas as pd

I=("n_income_attr_p","revenue","oper_cost")
B=("total_hldr_eqy_exc_min_int","total_assets","total_liab","oth_eqt_tools")
KEY=("ts_code","ann_date","f_ann_date","end_date","report_type")

def date_string(x):
    s=pd.Series(x,dtype="string")
    return s.where(s.str.fullmatch(r"\d{8}",na=False))

def period_ends(lo,hi):
    return [x.end_time.strftime("%Y%m%d") for x in pd.period_range(pd.Timestamp(lo),pd.Timestamp(hi),freq="Q")]

def previous_year(p):
    return str(int(p[:4])-1)+p[4:]

def report_versions(raw,period,kind,fields,cutoff,momentum):
    """First-report mode demands actual disclosure and strict T; momentum latest <= cutoff."""
    cols=list(fields)
    if raw.empty:return pd.DataFrame(columns=cols,index=pd.Index([],name="code"))
    missing=set(KEY+tuple(fields))-set(raw.columns)
    if missing:raise ValueError("Required report columns missing: "+str(sorted(missing)))
    a=raw.loc[date_string(raw.end_date).eq(period)].copy()
    a["report_type"]=a.report_type.astype(str).str.replace(r"\.0$","",regex=True)
    a=a.loc[a.report_type.isin(["1"] if momentum else ["1","4","5"])].copy()
    ann=date_string(a.ann_date); actual=date_string(a.f_ann_date)
    a["day"]=ann.where(actual.isna()|(ann.notna()&ann.ge(actual)),actual)
    a=a.loc[(a.day.ge(period)&(a.day.le(cutoff) if momentum else a.day.lt(cutoff))).fillna(False) & (True if momentum else actual.notna())].copy()
    if a.empty:return pd.DataFrame(columns=cols,index=pd.Index([],name="code"))
    pick=a.groupby("ts_code").day.transform("max" if momentum else "min")
    a=a.loc[a.day.eq(pick),["ts_code",*cols]].copy()
    a[cols]=a[cols].apply(pd.to_numeric,errors="coerce").replace([np.inf,-np.inf],np.nan)
    g=a.groupby("ts_code",sort=False)
    low,high=g[cols].min(),g[cols].max()
    valid=low.eq(high)
    if not momentum:valid &= g[cols].count().eq(g.size(),axis=0)
    ans=low.where(valid);ans.index.name="code"
    return ans

class Reports:
    def __init__(self,income_db,balance_db,alias=lambda x:x):
        self.sources={"income":(income_db,"income_vip",I),"balance":(balance_db,"balancesheet_vip",B)}
        self.alias=alias
    @lru_cache(maxsize=20)
    def raw(self,kind,period):
        db,ep,fields=self.sources[kind]
        row=db.execute("SELECT raw FROM source_data WHERE endpoint=? AND query_key=?",(ep,period)).fetchone()
        if row is None:raise ValueError("Missing archived report partition: "+ep+" "+period)
        f=pd.DataFrame(json.loads(row[0]))
        if "ts_code" in f:f["ts_code"]=f.ts_code.map(self.alias)
        return f
    @lru_cache(maxsize=70)
    def version(self,kind,period,cutoff,momentum=False):
        return report_versions(self.raw(kind,period),period,kind,self.sources[kind][2],cutoff,momentum)
    def ttm(self,p,c,m):
        now=self.version("income",p,c,m)["n_income_attr_p"]
        if p.endswith("1231"):return now
        return now+self.version("income",previous_year(p)[:4]+"1231",c,m)["n_income_attr_p"]-self.version("income",previous_year(p),c,m)["n_income_attr_p"]
    def ordinary(self,cutoff):
        # Latest available report period, even if the selected version has missing fields.
        t=pd.Timestamp(cutoff);lo=(t-pd.DateOffset(years=1)).strftime("%Y%m%d")
        candidates=sorted([p for p in period_ends(lo,cutoff) if lo<=p<cutoff],reverse=True)
        pieces=[];seen=set()
        for p in candidates:
            inc=self.version("income",p,cutoff)
            codes=inc.index.difference(list(seen),sort=False)
            seen.update(codes)
            b=self.version("balance",p,cutoff)
            previous=self.version("balance",previous_year(p),cutoff)["total_hldr_eqy_exc_min_int"]
            f=pd.DataFrame(index=codes)
            f["equity"]=b["total_hldr_eqy_exc_min_int"]
            f["prior_equity"]=previous
            f["profit_ttm"]=self.ttm(p,cutoff,False)
            f["assets"]=b["total_assets"];f["liabilities"]=b["total_liab"];f["period"]=p
            pieces.append(f)
        if not pieces:return pd.DataFrame(columns=["equity","prior_equity","profit_ttm","assets","liabilities","period"])
        out=pd.concat(pieces);out.index.name="code"
        return out.loc[out.equity.gt(0)&out.prior_equity.gt(0)&out.profit_ttm.gt(0)]
    def momentum_metrics(self,p,cutoff):
        inc=self.version("income",p,cutoff,True)
        prev=self.version("income",previous_year(p),cutoff,True)
        b=self.version("balance",p,cutoff,True)
        rev=inc.revenue.where(inc.revenue.gt(0));pr=prev.revenue.where(prev.revenue.gt(0))
        eq=b.total_hldr_eqy_exc_min_int-b.oth_eqt_tools.fillna(0)
        result=pd.DataFrame({"revenue_change":(rev/pr-1)*100,
                             "gross_margin_change":(1-inc.oper_cost/rev)*100,
                             "roe_change":self.ttm(p,cutoff,True)/eq.where(eq.gt(0))*100})
        return result.where(rev.gt(0)&pr.gt(0),axis=0)
    def fundamental_changes(self,cutoff,current,prior):
        return self.momentum_metrics(current,cutoff)-self.momentum_metrics(prior,cutoff)

def disclosure_window(signal,execution):
    t=pd.Timestamp(signal);e=pd.Timestamp(execution)
    monthend=t+pd.offsets.MonthEnd(0)
    candidates=[]
    for y in (t.year-1,t.year):
        candidates.extend([(f"{y}0430",f"{y}0331",f"{y-1}1231"),(f"{y}0831",f"{y}0630",f"{y}0331"),(f"{y}1031",f"{y}0930",f"{y}0630")])
    return max(x for x in candidates if pd.Timestamp(x[0])<=monthend and pd.Timestamp(x[0])<e)

def dividend_yields(raw,cutoff,caps):
    """raw only dated dividend archive partitions; no-event=0 per guide.
    For announced/implemented records, precise amount and date conflicts remain missing."""
    result=pd.Series(0.,index=caps.index)
    if raw.empty:return result
    low=(pd.Timestamp(cutoff)-pd.DateOffset(years=1)).strftime("%Y%m%d")
    a=raw.loc[raw.ex_date.astype(str).gt(low)&raw.ex_date.astype(str).le(cutoff)&raw.ts_code.isin(caps.index)].copy()
    invalid=set(a.loc[a.div_proc.isna(),"ts_code"])
    a=a.loc[a.div_proc.eq("实施")]
    sums={}
    for (c,period,ex),g in a.groupby(["ts_code","end_date","ex_date"],dropna=False):
        # Distinct original records with identical terms collapse to one event.
        ann=date_string(g.imp_ann_date)
        if ann.notna().all() and ann.max()>cutoff:continue
        money=pd.to_numeric(g.cash_div_tax,errors="coerce")
        share=pd.to_numeric(g.base_share,errors="coerce")
        if (pd.isna(period) or not ann.notna().all() or any(g[k].dropna().nunique()>1 for k in ("base_date","record_date","pay_date") if k in g) or money.isna().any() or share.isna().any()
            or money.nunique()!=1 or share.nunique()!=1 or money.iloc[0]<0 or share.iloc[0]<=0):
            invalid.add(c);continue
        # Tushare base_share is in ten-thousand shares; MC is in yuan.
        sums[c]=sums.get(c,0.)+float(money.iloc[0])*float(share.iloc[0])*10000.
    for c,v in sums.items():result[c]=v/caps[c]
    result.loc[list(invalid)]=np.nan
    return result
