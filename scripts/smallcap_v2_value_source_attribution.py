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
import smallcap_v2_financials as financial


def annotate_value_features():
    original=financial.financial_features
    original_versions=financial.versions
    def wrapper(tables,signal,MC):
        captured={}
        def record(rows,signal,latest=False,extra=False):
            result=original_versions(rows,signal,latest,extra)
            if latest and "NI" in rows: captured["income"]=result
            if latest and "EQUITY" in rows: captured["balance"]=result
            return result
        financial.versions=record
        try: out=original(tables,signal,MC)
        finally: financial.versions=original_versions
        s=pd.Timestamp(signal)
        def anchor(table):
            qs=[q for q in table if q.end_time.normalize()>=s-pd.DateOffset(years=1)]
            return max(qs) if qs else None
        def diagnose(table,k,ttm):
            q=anchor(table)
            if q is None:return "no_eligible_report"
            periods=[q] if not ttm or q.quarter==4 else [q,q-q.quarter,q-4]
            if any(p not in table for p in periods):return "missing_required_period"
            vals=[table[p].get(k,np.nan) for p in periods]
            if not all(np.isfinite(v) for v in vals):return "missing_or_conflicting_field"
            value=vals[0] if len(vals)==1 else vals[0]+vals[1]-vals[2]
            return "positive" if value>0 else "nonpositive_author_exclusion"
        for k,table,field,ttm in (("V1","income","NI",True),("V2","balance","EQUITY",False),("V3","income","TR",True)):
            state=diagnose(captured.get(table,{}),field,ttm)
            if (state=="positive")!=bool(np.isfinite(out[k]) and out[k]>0):
                raise ValueError("independent valuation state disagrees with actual eligibility")
            out[k+"_state"]=state
        return out
    financial.financial_features=wrapper

def value_breakdown(raw):
    r=raw.replace([np.inf,-np.inf],np.nan)
    required_without_value=[k for k in REQUIRED if k not in ("V1","V2","V3")]
    alone=r[required_without_value].notna().all(axis=1)&r[["V1","V2","V3"]].isna().any(axis=1)
    v=r.loc[alone,["V1_state","V2_state","V3_state"]]
    nonpositive=v.eq("nonpositive_author_exclusion").any(axis=1)
    unavailable=v.isin(["no_eligible_report","missing_required_period","missing_or_conflicting_field"]).any(axis=1)
    return {"only_value_blocks":int(alone.sum()),
            "known_nonpositive_author_exclusions":int(nonpositive.sum()),
            "unavailable_without_known_nonpositive":int((unavailable&~nonpositive).sum()),
            "both_nonpositive_and_unavailable":int((nonpositive&unavailable).sum()),
            "by_field":{k:{str(state):int(n) for state,n in v[k+"_state"].value_counts().items()} for k in ("V1","V2","V3")}}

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
    annotate_value_features()
    lo,hi=window(year);p=required(year)
    market=research.shard(root,"market",p["market"]);fin=research.shard(root,"finance",p["finance"]);div=research.shard(root,"dividend",p["dividend"])
    groups=calendar(market,lo,hi,root)
    seed=unseal(root/"history-seeds.enc")["years"][str(year)]
    meta=research.metadata(root)
    members,explain,delists,daily=research.panel(market,meta,lo,hi,seed=seed)
    dc=certified_codes(root,meta);stock=load_stock_only(root,div)
    results=[]
    for mm in {2017:[1],2018:[6],2023:[11],2024:[1]}[year]:
        m=pd.Period(f"{year}-{mm:02d}",freq="M")
        sig=groups[(m-1).strftime("%Y%m")][-1]
        capture={}
        def score_and_capture(r):
            capture["raw"]=r
            return candidate_scores(r)
        research.candidate_scores=score_and_capture
        ranks,complete,_=research.scores(market,fin,div,members,explain,sig,daily=daily,certified_dividend_codes=dc,certified_stock_only=stock,author_baseline=True)
        item={"month":str(m),**diagnostic(capture["raw"],complete,ranks),"value_breakdown":value_breakdown(capture["raw"])}
        results.append(item)
        print(json.dumps(item,allow_nan=False),flush=True)
    Path(f"value-{year}.json").write_text(json.dumps({"year":year,"scope":"author value eligibility: verified nonpositive versus unavailable; no imputation","months":results},allow_nan=False))
if __name__=="__main__":run(Path(sys.argv[1]),int(sys.argv[2]))
