"""Research-only January 2014 dual-account replay, not a formal result."""
from collections import Counter
from pathlib import Path
import json
import sys

import pandas as pd
from smallcap_v2_account import Mark, Session, Signal, direction, replay_both
from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, dynamic_weights, select
from smallcap_v2_offline_audit import (
    archived_dividend_smoke, archived_universe_smoke, archived_volatility_smoke,
    archived_residual_inputs, real_financial_feature_smoke,
)
from smallcap_v2_warmup import open_shards, positive

# Exact conditional rows from Actions run 49450905383, ordered by label close.
PREHEAT = [[-0.05252057,-0.01786566,0.08477214,-0.0706266,0.02346099],[-0.02705454,-0.04377408,0.02952959,-0.12279121,-0.03580655],[0.07281311,0.07891024,0.08124157,0.15035844,-0.03462898],[-0.01711744,-0.01076701,0.14111515,0.06110911,0.0615772],[-0.03696468,-0.21572728,0.02060287,-0.31272751,0.09756832],[0.04442373,-0.11181545,0.10925459,-0.01366088,0.08699406],[0.01973656,-0.17192185,-0.00070811,-0.14036859,0.10860878],[0.16653511,0.29054263,-0.15723151,0.27264623,-0.15561823],[0.11621352,-0.01310881,0.11076196,-0.02525731,0.00643497],[0.06440178,0.19038277,0.06224839,0.2317667,-0.14498964],[-0.02171619,-0.20796726,0.12466038,-0.26480238,0.13154839],[0.08404956,0.05714919,0.20861169,0.03519137,0.07032857]]
SIGNAL="20131231"
ENTRY="20140102"


def partition(db, endpoint, day):
    matched=db.execute("SELECT raw,rows FROM source_data WHERE endpoint=? AND query_key=?", (endpoint,day)).fetchall()
    if len(matched)!=1:
        raise ValueError("missing_or_ambiguous_"+endpoint)
    raw,n=matched[0]
    rows=json.loads(raw)
    if len(rows)!=n or any(x.get("trade_date")!=day or not x.get("ts_code") for x in rows):
        raise ValueError("invalid_partition_"+endpoint)
    if endpoint=="suspend_d":
        return {x["ts_code"] for x in rows}
    if endpoint=="stk_limit":
        import math
        combined={}
        for x in rows:
            row=combined.setdefault(x["ts_code"],dict(x,up_limit=None,down_limit=None))
            for field,strict in (("up_limit",min),("down_limit",max)):
                try: value=float(x.get(field))
                except (ValueError,TypeError): continue
                if math.isfinite(value) and value>0:
                    row[field]=value if row[field] is None else strict(value,row[field])
        return combined
    by_code={x["ts_code"]:x for x in rows}
    if len(by_code)!=n:
        raise ValueError("duplicate_security_"+endpoint)
    return by_code


def main(root):
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    execution=open_shards(root,"execution_2014")
    meta=root/"metadata.enc.json"
    stamp=pd.Timestamp("2013-12-31")
    universe=archived_universe_smoke(market,meta,mark=SIGNAL,for_candidates=True)
    data=real_financial_feature_smoke(finance,market,pool=universe,signal=stamp.date())
    caps={k:v for k,v in zip(data.code,data.MC) if positive(v)}
    data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,signal=stamp.date()))
    data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=SIGNAL))
    momentum,_=archived_residual_inputs(market,meta,set(data.code),mark=SIGNAL,start="20101201")
    data["Jraw"]=data.code.map(momentum)
    cand,_,_=candidate_scores(data)
    matrix=pd.DataFrame(PREHEAT,index=pd.period_range("2013-01","2013-12",freq="M"),columns=FIVE)
    w,info=dynamic_weights(matrix,"2013-12")
    if info["fallback"]:
        raise ValueError("conditional preheat matrix did not feed the solve")
    selected=tuple(select(cand,w).code)
    only_d=int((data.D.isna() & data[[k for k in REQUIRED if k!="D"]].notna().all(axis=1)).sum())
    print(json.dumps(dict(jan2014ProvisionalSelection=dict(signal=SIGNAL,entry=ENTRY,
        candidateCount=len(cand),selectedCount=len(selected),onlyDividendMissing=only_d,
        fiveFactorWeights=info["finalWeights"],sizeWeight=info["sizeWeight"],formal=False))),flush=True)
    days=list(pd.bdate_range("2014-01-02","2014-01-30").strftime("%Y%m%d"))
    if len(days)!=21 or days!=[k for k, in market.execute(
          "SELECT query_key FROM source_data WHERE endpoint='daily' AND query_key>'20131231' AND query_key<='20140131' ORDER BY query_key")]:
        raise ValueError("January 2014 session calendar mismatch")
    previous={}
    q=partition(market,"daily",SIGNAL)
    adj=partition(market,"adj_factor",SIGNAL)
    for sym in selected:
        px,af=q.get(sym,{}).get("close"),adj.get(sym,{}).get("adj_factor")
        if positive(px) and positive(af):
            previous[sym]=px*af
    sessions=[Session(SIGNAL,{})]
    entry_allowed=0
    blocked=None
    for day in days:
        try:
            q=partition(market,"daily",day)
            adj=partition(market,"adj_factor",day)
            limits=partition(execution,"stk_limit",day)
            halted=partition(execution,"suspend_d",day)
        except ValueError as exc:
            blocked={"day":day,"reason":str(exc)}
            break
        marks={}; issues=Counter()
        for sym in selected:
            o=q.get(sym,{})
            a=adj.get(sym,{}).get("adj_factor")
            px,pre=o.get("close"),o.get("pre_close")
            up,dn=[limits.get(sym,{}).get(i) for i in ("up_limit","down_limit")]
            if sym not in previous:
                issues["no_initial_adjusted_basis"]+=1
                continue
            if not (positive(px) and positive(a) and positive(o.get("vol"))):
                if sym in halted and not positive(o.get("vol")):
                    marks[sym]=Mark(1.,False,False)
                else:
                    issues["unverified_close"]+=1
                continue
            value=px*a
            if sym in halted:
                buy=sell=False
            elif positive(up) and positive(dn) and up>=dn and positive(pre):
                buy,sell=direction(px,pre,up,dn,None,True,False,True,day)
            else:
                issues["unverified_limit_boundary"]+=1
                continue
            marks[sym]=Mark(value/previous[sym],buy,sell)
            previous[sym]=value
        if issues:
            blocked={"day":day,"reason":"unverified_execution_inputs","counts":dict(issues)}
            break
        if day==ENTRY:
            entry_allowed=sum(m.can_buy for m in marks.values())
        sessions.append(Session(day,marks))
    report={"verifiedDays":len(sessions)-1,"expectedDays":len(days),"lastDate":sessions[-1].date,
            "entryMayBuy":entry_allowed,"blocker":blocked,"fullCalendarMonth":blocked is None,
            "formal":False,"actualOrdersSent":False}
    if len(sessions)>1:
        monthly,full,risk=replay_both(sessions,[Signal(SIGNAL,ENTRY,selected)])
        for name,account in (("fullStock",full),("volatilityControl",risk)):
            row=account[-1]
            report[name]={"netReturnThroughLastVerifiedClose":row["nav"]-1,
                "feesPerUnit":sum(d["fees"] for d in account),"positions":len(row["holdings"]),
                "initialFilledPositions":len(account[1]["holdings"])}
    print(json.dumps({"jan2014ProvisionalDualAccount":report}),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
