"""Identify mandatory-field exclusions without imputing inputs or changing author gates."""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
import smallcap_v2_2024_minimal_research as research
from smallcap_v2_full_history_research import window,required,calendar,unseal,seal
from smallcap_v2_factors import REQUIRED,candidate_scores
from smallcap_v2_dividend_certificate import certified_codes
from smallcap_v2_verified_stock_overlay import load_stock_only
import smallcap_v2_financials as financial
from collections import Counter


def annotate():
    original=financial.financial_features; original_versions=financial.versions
    keys={"NI":"income","EX":"extra","REV":"income","TR":"income","COST":"income",
          "ASSET":"balance","EQUITY":"balance","OCF":"cash"}
    def wrapped(tables,signal,MC):
        captured={}
        def recorder(rows,signal,latest=False,extra=False):
            result=original_versions(rows,signal,latest,extra)
            if not latest:
                for key,table in keys.items():
                    if key in rows:captured[table]=result
            return result
        financial.versions=recorder
        try:out=original(tables,signal,MC)
        finally:financial.versions=original_versions
        q=max((q for q in captured.get("income",{}) if q.end_time.normalize()>=pd.Timestamp(signal)-pd.DateOffset(years=1)),default=None)
        if q is None:
            out["financial_request_json"]=json.dumps({"no_anchor":True});return out
        def v(k,p):return [(i,p) for i in ("NI","EX")] if k=="AP" else [(k,p)]
        def sq(k,p):return v(k,p)+(v(k,p-1) if p.quarter!=1 else [])
        def ttm(k,p):return v(k,p)+(v(k,p-p.quarter)+v(k,p-4) if p.quarter!=4 else [])
        def avg(k,p):return v(k,p)+v(k,p-4)
        def delta(p):return sq("AP",p)+sq("AP",p-4)
        def roe(p):return ttm("AP",p)+avg("EQUITY",p)
        def gm(p):return sq("REV",p)+sq("COST",p)
        deps={"M1":delta(q)+delta(q-1)+v("ASSET",q-4),
              "M2":gm(q)+gm(q-4),"M3":roe(q)+roe(q-1),"Q1":roe(q),
              "Q2":ttm("REV",q)+ttm("COST",q)+avg("ASSET",q),
              "Q3":ttm("OCF",q)+avg("ASSET",q),"G1":delta(q)+v("ASSET",q-4),
              "G2":ttm("TR",q)+ttm("TR",q-4)}
        payload={}
        for metric,needed in deps.items():
            if np.isfinite(out[metric]):continue
            gaps=[]
            for key,p in sorted(set(needed)):
                tab=captured.get(keys[key],{})
                if p not in tab:state="period_unavailable_asof"
                elif not np.isfinite(tab[p].get(key,np.nan)):state="field_missing_or_conflicting"
                else:continue
                gaps.append({"table":keys[key],"field":key,"period":p.end_time.strftime("%Y%m%d"),"state":state})
            payload[metric]=gaps
        out["financial_request_json"]=json.dumps(payload)
        return out
    financial.financial_features=wrapped

def queue(raw,year,signal):
    r=raw.replace([np.inf,-np.inf],np.nan)
    required_group=["M1","M2","M3"] if year==2018 else ["Q1","Q2","Q3","G1","G2"]
    other=[k for k in REQUIRED if k not in required_group]
    mask=r[other].notna().all(axis=1)&r[required_group].isna().any(axis=1)
    if year==2023:mask &= r.code.str.endswith(".BJ")
    entries=[]; summary=Counter(); unique=set()
    for row in r.loc[mask].to_dict("records"):
        payload=json.loads(row["financial_request_json"])
        metrics=[k for k in required_group if pd.isna(row[k])]
        requests={}
        for k in metrics:
            gaps=payload.get(k,[])
            if not gaps:summary["missing_metric_without_unavailable_source"]+=1
            for gap in gaps:
                ident=(gap["table"],gap["field"],gap["period"],gap["state"])
                requests[ident]=gap
        for ident in requests:
            unique.add((row["code"],*ident))
        for gap in requests.values():summary[gap["state"]]+=1;summary["table_"+gap["table"]]+=1
        if payload.get("no_anchor"):summary["no_anchor"]+=1
        entries.append({"code":row["code"],"signal":signal,"metrics":metrics,"source_requests":list(requests.values()),"no_anchor":bool(payload.get("no_anchor"))})
    return entries,{"target_stock_count":len(entries),"stock_field_period_requests":len(unique),
                    "stocks_with_source_requests":sum(bool(x["source_requests"]) for x in entries),
                    "counts":dict(summary)}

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
    annotate()
    lo,hi=window(year);p=required(year)
    market=research.shard(root,"market",p["market"]);fin=research.shard(root,"finance",p["finance"]);div=research.shard(root,"dividend",p["dividend"])
    groups=calendar(market,lo,hi,root)
    seed=unseal(root/"history-seeds.enc")["years"][str(year)]
    meta=research.metadata(root)
    members,explain,delists,daily=research.panel(market,meta,lo,hi,seed=seed)
    dc=certified_codes(root,meta);stock=load_stock_only(root,div)
    results=[]
    for mm in {2018:[6],2023:[11]}[year]:
        m=pd.Period(f"{year}-{mm:02d}",freq="M")
        sig=groups[(m-1).strftime("%Y%m")][-1]
        capture={}
        def score_and_capture(r):
            capture["raw"]=r
            return candidate_scores(r)
        research.candidate_scores=score_and_capture
        ranks,complete,_=research.scores(market,fin,div,members,explain,sig,daily=daily,certified_dividend_codes=dc,certified_stock_only=stock,author_baseline=True)
        entries,summary=queue(capture["raw"],year,sig)
        seal(Path(f"finance-queue-{year}.enc"),{"entries":entries,"scope":"source leads, not proof of missing report or recoverability"})
        item={"month":str(m),"targeted_financial_queue":summary}
        results.append(item)
        print(json.dumps(item,allow_nan=False),flush=True)
    Path(f"finance-queue-{year}.json").write_text(json.dumps({"year":year,"scope":"necessary author field exclusions; no assumption missing data can be recovered","months":results},allow_nan=False))
if __name__=="__main__":run(Path(sys.argv[1]),int(sys.argv[2]))
