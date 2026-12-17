"""Identify mandatory-field exclusions without imputing inputs or changing author gates."""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
import smallcap_v2_2024_minimal_research as research
from smallcap_v2_full_history_research import window,required,calendar,unseal
from smallcap_v2_factors import REQUIRED,candidate_scores
from smallcap_v2_dividend_certificate import certified_codes
from smallcap_v2_verified_stock_overlay import load_stock_only

def diagnostic(raw,complete,candidates):
    r=raw.replace([np.inf,-np.inf],np.nan)
    missing=r[REQUIRED].isna()
    for k in ("V1","V2","V3"):
        missing[k]|=r[k].le(0)
    group={"earningsMomentum":["M1","M2","M3"],"qualityGrowth":["Q1","Q2","Q3","G1","G2"],
           "value":["V1","V2","V3"],"dividend":["D"]}
    groups=pd.DataFrame({k:missing[v].any(axis=1) for k,v in group.items()})
    count=groups.sum(axis=1)
    bse=r.code.str.endswith(".BJ")
    if (~missing.any(axis=1)).sum()!=len(complete):
        raise ValueError("mandatory missing breakdown differs from actual screen")
    return {"small_pool":len(r),"complete":len(complete),"candidates":len(candidates),
        "mandatory_missing_total":int((count>0).sum()),
        "mandatory_field_missing_or_invalid":{k:int(missing[k].sum()) for k in REQUIRED},
        "missing_group_any":{k:int(groups[k].sum()) for k in group},
        "only_this_group_blocks":{k:int((groups[k]&(count==1)).sum()) for k in group},
        "industry_missing_candidates":int(candidates.industry.isna().sum()),
        "industry_neutral_candidates":int(candidates.S.eq(.5).sum()),
        "optional_lowvol_missing_complete":int(complete.Lraw.isna().sum()),
        "optional_residual_missing_complete":int(complete.Jraw.isna().sum()),
        "bse_pool":int(bse.sum()),"bse_complete":int(complete.code.str.endswith(".BJ").sum()),
        "bse_candidates":int(candidates.code.str.endswith(".BJ").sum()),
        "bse_only_this_group_blocks":{k:int((groups[k]&(count==1)&bse).sum()) for k in group}}

def run(root,year):
    lo,hi=window(year);p=required(year)
    market=research.shard(root,"market",p["market"]);fin=research.shard(root,"finance",p["finance"]);div=research.shard(root,"dividend",p["dividend"])
    groups=calendar(market,lo,hi,root)
    seed=unseal(root/"history-seeds.enc")["years"][str(year)]
    meta=research.metadata(root)
    members,explain,delists,daily=research.panel(market,meta,lo,hi,seed=seed)
    dc=certified_codes(root,meta);stock=load_stock_only(root,div)
    results=[]
    for mm in {2016:[11,12],2017:[1,6,12],2018:[1,6,10],2023:[10,11,12],2024:[1,2]}[year]:
        m=pd.Period(f"{year}-{mm:02d}",freq="M")
        sig=groups[(m-1).strftime("%Y%m")][-1]
        capture={}
        def score_and_capture(r):
            capture["raw"]=r
            return candidate_scores(r)
        research.candidate_scores=score_and_capture
        ranks,complete,_=research.scores(market,fin,div,members,explain,sig,daily=daily,certified_dividend_codes=dc,certified_stock_only=stock,author_baseline=True)
        item={"month":str(m),**diagnostic(capture["raw"],complete,ranks)}
        results.append(item)
        print(json.dumps(item,allow_nan=False),flush=True)
    Path(f"pool-{year}.json").write_text(json.dumps({"year":year,"scope":"necessary author field exclusions; no assumption missing data can be recovered","months":results},allow_nan=False))
if __name__=="__main__":run(Path(sys.argv[1]),int(sys.argv[2]))
