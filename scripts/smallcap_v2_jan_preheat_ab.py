"""One-month trade replay changing only the 2013 IC bootstrap matrix."""
import json
from pathlib import Path
import sys
from collections import defaultdict

import pandas as pd
from smallcap_v2_factors import FIVE, candidate_scores, dynamic_weights, select
from smallcap_v2_jan2014_pilot import PREHEAT, SIGNAL
from smallcap_v2_offline_audit import (archived_dividend_smoke, archived_universe_smoke,
    archived_volatility_smoke, archived_residual_inputs, real_financial_feature_smoke)
from smallcap_v2_warmup import listing_payload, open_shards, positive
from smallcap_v2_preheat_dividend import evidence
from smallcap_v2_halt_fixed_roster import Signal, month_groups, sessions_for_signals, verified_replay, stats

def matrix(root):
    rows={}
    for p in sorted(root.glob("ic-*.log")):
        for line in p.read_text(errors="replace").splitlines():
            at=line.find('{"paired2013DividendIC":')
            if at<0:
                continue
            row=json.JSONDecoder().raw_decode(line[at:])[0]["paired2013DividendIC"]
            m=pd.Timestamp(row["end"]).to_period("M")
            if m in rows:
                raise ValueError("duplicate completed IC month")
            rows[m]=row
    labels=pd.period_range("2013-01","2013-12",freq="M")
    if set(rows)!=set(labels):
        raise ValueError("all twelve completed preheat months required")
    for j,m in enumerate(labels):
        if len(rows[m]["corrected"])!=5 or any(abs(a-b)>1e-7 for a,b in zip(PREHEAT[j],rows[m]["baseline"])):
            raise ValueError("wrong baseline preheat matrix")
    return [pd.DataFrame(v,index=labels,columns=FIVE) for v in (PREHEAT,[rows[m]["corrected"] for m in labels])]

def main(root):
    before,after=matrix(root)
    solutions=[dynamic_weights(m,"2013-12") for m in (before,after)]
    if any(info["fallback"] for _,info in solutions):
        raise ValueError("preheat contains missing weights")
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    execution=open_shards(root,"execution_2014")
    meta=root/"metadata.enc.json"
    day=month_groups(market)[0]
    pool=archived_universe_smoke(market,meta,mark=SIGNAL,for_candidates=True)
    t=pd.Timestamp(SIGNAL)
    data=real_financial_feature_smoke(finance,market,pool=pool,signal=t.date())
    caps={c:mc for c,mc in zip(data.code,data.MC) if positive(mc)}
    data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,signal=t.date(),certified_stock_only=evidence(root)))
    data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=SIGNAL))
    j,_=archived_residual_inputs(market,meta,set(data.code),mark=SIGNAL,start="20101201")
    data["Jraw"]=data.code.map(j)
    ranks,_,_=candidate_scores(data)
    if len(ranks)!=469:
        raise ValueError("baseline corrected candidate universe mismatch")
    rosters=[list(select(ranks,weights).code) for weights,_ in solutions]
    delist=defaultdict(set)
    for row in listing_payload(meta):
        if row.get("ts_code") and row.get("delist_date"):
            delist[row["ts_code"]].add(row["delist_date"])
    amounts=[]
    for names in rosters:
        signal=[Signal(SIGNAL,day[0],tuple(names))]
        sessions,error=sessions_for_signals(market,execution,[day],signal,delist,reviewed=True)
        result,account=verified_replay(sessions,signal)
        if not result or error or account or len(result[2])-1!=len(day):
            print(json.dumps({"jan2014DividendPreheatIncomplete":error or account or "missing sessions"}),flush=True)
            return
        amounts.append(stats(result[2]))
    if abs(amounts[0]["netReturn"]-.033269266972571376)>1e-9:
        raise ValueError("baseline January NAV did not match verified result")
    print(json.dumps({"jan2014DividendPreheatAB":{"expectedSessions":len(day),
          "baseline":amounts[0],"corrected":amounts[1],
          "changedIcMonths":int((before.sub(after).abs().gt(1e-7)).any(axis=1).sum()),
          "changedTargetCount":len(set(rosters[1])-set(rosters[0])),
          "finalWeights":[info["finalWeights"] for _,info in solutions]}}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
