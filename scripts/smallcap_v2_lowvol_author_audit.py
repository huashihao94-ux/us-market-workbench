"""Author low-volatility audit; only diagnostic, no change to production factors."""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
from smallcap_v2_full_history_research import window,required,calendar,unseal
from smallcap_v2_2024_minimal_research import shard,panel,metadata,scores,research_ic_labels
from smallcap_v2_factors import low_vol,pct,monthly_ic
from smallcap_v2_dividend_certificate import certified_codes
from smallcap_v2_verified_stock_overlay import load_stock_only

def quotes(market,days,codes):
    fields={"daily":{},"adj_factor":{}}
    scope=set(codes)
    for ep,d,raw,n in market.execute("SELECT endpoint,query_key,raw,rows FROM source_data WHERE endpoint IN ('daily','adj_factor') AND query_key BETWEEN ? AND ?",(days[0],days[-1])):
        rows=json.loads(raw)
        assert len(rows)==n
        if ep=="daily":
            fields[ep][d]={r["ts_code"]:float(r["close"]) for r in rows if r["ts_code"] in scope and r.get("vol") and float(r["vol"])>0 and r.get("close") and float(r["close"])>0}
        else:
            fields[ep][d]={r["ts_code"]:float(r["adj_factor"]) for r in rows if r["ts_code"] in scope and r.get("adj_factor") and float(r["adj_factor"])>0}
    assert all(set(f)==set(days) for f in fields.values())
    def matrix(ep):return pd.DataFrame.from_dict(fields[ep],orient="index").reindex(index=days,columns=codes)
    x=matrix("daily")*matrix("adj_factor")
    return x.where(np.isfinite(x)&(x>0))

def run(root,year):
    lo,hi=window(year);p=required(year)
    market=shard(root,"market",p["market"]);fin=shard(root,"finance",p["finance"]);div=shard(root,"dividend",p["dividend"])
    groups=calendar(market,lo,hi,root)
    seed=unseal(root/"history-seeds.enc")["years"][str(year)]
    meta=metadata(root)
    members,explain,delists,daily=panel(market,meta,lo,hi,seed=seed)
    dcode=certified_codes(root,meta)
    stock=load_stock_only(root,div)
    results=[]
    # Predeclared dates across material drawdown and BSE period, not tuned to outcomes.
    months={2016:[11,12],2017:[1,6,12],2018:[1,6,10],2023:[10,11,12],2024:[1,2]}[year]
    for mm in months:
        m=pd.Period(f"{year}-{mm:02d}",freq="M")
        sig=groups[(m-1).strftime("%Y%m")][-1]; days=groups[m.strftime("%Y%m")]
        ranks,complete,_=scores(market,fin,div,members,explain,sig,daily=daily,certified_dividend_codes=dcode,certified_stock_only=stock,author_baseline=True)
        codes=list(complete.code)
        span=list(daily.loc[:sig].tail(253).index)
        x=quotes(market,span,codes)
        prior=x.div(x.ffill().shift(1))-1
        adjacent=x.div(x.shift(1))-1
        current=daily.reindex(index=span,columns=codes).tail(252)
        direct=prior.tail(252)
        comparable=current.notna()&direct.notna()
        disagreements=(abs(current-direct)>1e-10)&comparable
        label=research_ic_labels(daily,days[0],days[-1],ranks.code,delists)
        baseline=monthly_ic(ranks,label)["L"]
        item={"month":str(m),"complete":len(complete),"candidates":len(ranks),
              "paired_return_disagreements":int(disagreements.sum().sum()),
              "paired_returns":int(comparable.sum().sum()),
              "cross_gap_returns":int((prior.notna()&adjacent.isna()).tail(252).sum().sum()),
              "baseline_ic":float(baseline) if np.isfinite(baseline) else None}
        for name,ret in (("previous_valid_direct",prior),("adjacent_session_diagnostic",adjacent)):
            vol=low_vol(ret.tail(252))
            alt=complete.copy()
            alt["L"]=alt.code.map(pct(vol).fillna(.5))
            c=alt.loc[alt.code.isin(ranks.code)]
            ic=monthly_ic(c,label)["L"]
            item[name]={"valid_scores":int(vol.notna().sum()),"ic":float(ic) if np.isfinite(ic) else None}
        results.append(item)
        print(json.dumps(item,allow_nan=False),flush=True)
    Path(f"lowvol-{year}.json").write_text(json.dumps({"year":year,"scope":"diagnostic; no author rule change","months":results},allow_nan=False))
if __name__=="__main__":run(Path(sys.argv[1]),int(sys.argv[2]))
