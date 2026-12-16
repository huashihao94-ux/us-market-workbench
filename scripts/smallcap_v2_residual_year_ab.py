"""2014 research: isolate the corrected historical residual return eligibility."""
from collections import defaultdict
import json
from pathlib import Path
import sys

import pandas as pd
from smallcap_v2_factors import candidate_scores, dynamic_weights, monthly_ic, select
from smallcap_v2_jan2014_pilot import SIGNAL
from smallcap_v2_jan_preheat_ab import matrix
from smallcap_v2_halt_fixed_roster import Signal, month_groups, sessions_for_signals, verified_replay, stats
from smallcap_v2_offline_audit import (archived_dividend_smoke, archived_universe_smoke,
    archived_volatility_smoke, real_financial_feature_smoke)
from smallcap_v2_residual_scope_ab import paired_residual_inputs
from smallcap_v2_preheat_dividend import evidence
from smallcap_v2_warmup import open_shards, listing_payload, archive_windows, positive

def main(root):
    _, preheat = matrix(root)
    modes=("legacy","reviewed")
    ic={name:preheat.copy() for name in modes}
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    execution=open_shards(root,"execution_2014")
    meta=root/"metadata.enc.json"
    attested=evidence(root)
    delist=defaultdict(set)
    for row in listing_payload(meta):
        if row.get("ts_code") and row.get("delist_date"):
            delist[row["ts_code"]].add(row["delist_date"])
    months=month_groups(market)
    plans={name:[] for name in modes}
    audit=[]
    stamp=SIGNAL
    for days in months:
        t=pd.Timestamp(stamp)
        pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
        data=real_financial_feature_smoke(finance,market,pool=pool,signal=t.date())
        caps={k:v for k,v in zip(data.code,data.MC) if positive(v)}
        codes=set(data.code)
        data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,signal=t.date(),certified_stock_only=attested))
        data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=codes,signal=stamp))
        variants,extra=paired_residual_inputs(market,meta,codes,mark=stamp,
                          start=(t.to_period("M")-36).start_time.strftime("%Y%m%d"))
        ranks={}
        targets={}
        for name in modes:
            current=data.assign(Jraw=data.code.map(variants[name]))
            ranks[name],_,_=candidate_scores(current)
            w,info=dynamic_weights(ic[name],t.to_period("M"))
            targets[name]=info["finalWeights"]
            plans[name].append(Signal(stamp,days[0],tuple(select(ranks[name],w).code)))
        if set(ranks["legacy"].code)!=set(ranks["reviewed"].code):
            raise ValueError("residual score changed non-residual eligibility")
        rec={"signal":stamp,"execution":days[0],"lastClose":days[-1],
             "replacements":len(set(plans["reviewed"][-1].stocks)-set(plans["legacy"][-1].stocks)),
             "additionalOwnReturnObservations":extra,"factorWeights":targets}
        audit.append(rec)
        print(json.dumps({"residual2014Signal":rec}),flush=True)
        if days is not months[-1]:
            codes=set(ranks["legacy"].code)
            labels,_=archive_windows(market,codes,days[0],days[-1],(t-pd.DateOffset(months=3)).strftime("%Y%m%d"),days)
            labels.update({code:-1. for code in codes if any(days[0]<d<=days[-1] for d in delist.get(code,()))})
            month=pd.Timestamp(days[-1]).to_period("M")
            for name in modes:
                ic[name].loc[month]=monthly_ic(ranks[name],pd.Series(labels,dtype=float))
        stamp=days[-1]
    n=sum(map(len,months))
    output={}
    for name,plan in plans.items():
        sessions,source_block=sessions_for_signals(market,execution,months,plan,delist,reviewed=True)
        result,account_block=verified_replay(sessions,plan)
        verified=len(result[1])-1 if result else 0
        output[name]={"verifiedSessions":verified,"blocker":source_block or account_block,
                      "full":stats(result[1]) if result else None,"dynamic":stats(result[2]) if result else None}
        if verified==n and name=="legacy":
            for key,v in (("full",.6289918406567061),("dynamic",.5501355664754919)):
                if abs(output[name][key]["netReturn"]-v)>1e-9:
                    raise ValueError("legacy 2014 baseline failed to reproduce")
    print(json.dumps({"residual2014ContinuousAB":{"expectedSessions":n,"months":audit,
        "formal":False,"shared2013BootstrapNotRecomputed":True,"recomputed2014RollingIC":True,
        "variants":output,"comparableFullYear":all(v["verifiedSessions"]==n and not v["blocker"] for v in output.values())}}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
