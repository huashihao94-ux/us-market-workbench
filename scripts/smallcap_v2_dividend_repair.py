"""Recompute first A-share rebalance with explicitly resolved cash terms only."""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import sys
import time

import pandas as pd
from smallcap_v2_2014_benchmark import month_groups, sessions_for_signals, stats, verified_replay
from smallcap_v2_account import Signal
from smallcap_v2_dividend_audit import term_failures
from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, dynamic_weights, select
from smallcap_v2_jan2014_pilot import ENTRY, PREHEAT, SIGNAL
from smallcap_v2_offline_audit import (archived_dividend_smoke, archived_universe_smoke,
    archived_volatility_smoke, archived_residual_inputs, real_financial_feature_smoke)
from smallcap_v2_warmup import open_shards, positive

FIELDS="ts_code,end_date,div_proc,cash_div,cash_div_tax,stk_div,stk_bo_rate,stk_co_rate,base_share,base_date,record_date,ex_date,pay_date,imp_ann_date"
IDENTITY=("ts_code","end_date","record_date","ex_date","imp_ann_date")

def identity(row):
    return tuple(row.get(k) for k in IDENTITY)

def finite(value):
    try:
        x=float(value)
        return x if math.isfinite(x) else None
    except (TypeError,ValueError):
        return None

def certified_kind(row, signal):
    issues,_=term_failures(row,signal)
    gross,net=map(finite,(row.get("cash_div_tax"),row.get("cash_div")))
    if gross is not None and gross>0 and not issues and (net is None or 0<=net<=gross):
        return "cash"
    if (gross==0 and (net is None or net==0) and (row.get("pay_date") in (None,"") or pd.isna(row.get("pay_date")))
        and set(issues) <= {"pay_date_missing_or_invalid"}
        and any(positive(row.get(k)) for k in ("stk_div","stk_bo_rate","stk_co_rate"))):
        return "stock_only"
    return None

def correction(old, exact, signal):
    # Ambiguous/contradictory matching rows never replace a historical row.
    old_id=identity(old)
    matches=[r for r in exact if identity(r)==old_id]
    if not matches:
        return None,None
    pairs={(certified_kind(r,signal),tuple(str(r.get(k)) for k in FIELDS.split(","))) for r in matches}
    if len(pairs)!=1:
        return None,None
    kind=certified_kind(matches[0],signal)
    return kind,matches[0] if kind else None

class DividendOverlay:
    def __init__(self,db,patch):
        self.db,self.patch=db,patch
    def execute(self,sql,args):
        source=self.db.execute(sql,args)
        if not sql.startswith("SELECT query_key,raw,rows FROM source_data"):
            return source
        def records():
            for day, raw, n in source:
                rows=json.loads(raw)
                if len(rows)!=n:
                    raise ValueError("source dividend count mismatch")
                out=[]
                for row in rows:
                    kind,replacement=self.patch.get(identity(row),(None,None))
                    out.append(replacement if kind=="cash" else row)
                yield day,json.dumps(out),n
        return records()

def fixtures():
    from smallcap_v2_dividend_notice import certifies
    stamp=pd.Timestamp("2013-12-31").date()
    a=dict(ts_code="fixture",end_date="20121231",record_date="20130708",ex_date="20130709",
           imp_ann_date="20130701",div_proc="实施",cash_div_tax=0,cash_div=0,
           base_share=100,stk_div=0.3,pay_date=None)
    assert certified_kind(a,stamp)=="stock_only"
    assert certified_kind(dict(a,cash_div_tax=None),stamp) is None
    assert certified_kind(dict(a,cash_div=0.1),stamp) is None
    assert certified_kind(dict(a,stk_div=0),stamp) is None
    assert certified_kind(dict(a,imp_ann_date="20140101"),stamp) is None
    assert certified_kind(dict(a,pay_date="20130710",cash_div_tax=0.2),stamp)=="cash"
    assert correction(a,[a,dict(a,cash_div=0.1)],stamp)==(None,None)
    assert correction(a,[dict(a,ex_date="20130710")],stamp)==(None,None)
    t="公司不派发现金红利，每10股转增3股。股权登记日2013年7月8日，除权除息日2013年7月9日。"
    assert certifies(t,a)
    assert not certifies(t.replace("7月9日","7月10日"),a)
    assert not certifies(t+"另派发现金红利0.50元。",a)
    print('{"dividendRepairFixtures":11}',flush=True)

def main(root):
    from smallcap_v2_dividend_notice import build_session, verify
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    archive=open_shards(root,"dividend_old","dividend_new")
    execution=open_shards(root,"execution_2014")
    stamp=pd.Timestamp("2013-12-31").date()
    meta=root/"metadata.enc.json"
    pool=archived_universe_smoke(market,meta,mark=SIGNAL,for_candidates=True)
    data=real_financial_feature_smoke(finance,market,pool=pool,signal=stamp)
    caps={c:v for c,v in zip(data.code,data.MC) if positive(v)}
    known=archived_dividend_smoke(market,archive,caps=caps,signal=stamp)
    eligible=set(data.loc[data[[k for k in REQUIRED if k!="D"]].notna().all(axis=1),"code"])
    missing=eligible-set(known)
    focus=defaultdict(list)
    for raw, in archive.execute("SELECT raw FROM source_data WHERE endpoint='dividend' AND query_key>? AND query_key<=?",("20121231",SIGNAL)):
        for row in json.loads(raw):
            if row["ts_code"] in missing and term_failures(row,stamp)[0]:
                focus[row["ts_code"]].append(row)
    assert len(focus)==15 and sum(map(len,focus.values()))==15,"unexpected historical cohort"
    # Exact-code vendor lookup already returned no explicit pretax cash for all 15.
    # Use the original delimited cohort but query only public notice dates, not securities.
    patch={}
    counts=Counter()
    cache={}
    with build_session() as session:
        for rows in focus.values():
            for old in rows:
                try:
                    result=verify(session,cache,old)
                except Exception:
                    counts["officialNoticeQueryError"]+=1
                    continue
                counts[result]+=1
                if result=="stock_only":
                    patch[identity(old)]=(result,old)
                time.sleep(0.6)
    repaired=archived_dividend_smoke(market,DividendOverlay(archive,patch),caps=caps,signal=stamp,
        certified_stock_only={key for key,(kind,_) in patch.items() if kind=="stock_only"})
    print(json.dumps({"januaryDividendRepair":{"targetIssuers":len(focus),"evidence":dict(counts),
        "restoredUsableYields":len(set(repaired)-set(known)),
        "archiveChanged":False,"formal":False}}),flush=True)
    if known==repaired:
        print('{"januaryDividendReplay":{"changed":false,"reason":"no_verified_cash_yield_change","samePublishedJanuaryReturn":0.033269266973}}')
        return
    data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=SIGNAL))
    j,_=archived_residual_inputs(market,meta,set(data.code),mark=SIGNAL,start="20101201")
    data["Jraw"]=data.code.map(j)
    w,_=dynamic_weights(pd.DataFrame(PREHEAT,index=pd.period_range("2013-01",periods=12,freq="M"),columns=FIVE),"2013-12")
    out={}
    rosters={}
    jan=month_groups(market)[:1]
    for name,divs in (("baseline",known),("corrected",repaired)):
        data["D"]=data.code.map(divs)
        candidates,_,_=candidate_scores(data)
        picks=tuple(select(candidates,w).code)
        rosters[name]=picks
        signals=[Signal(SIGNAL,ENTRY,picks)]
        days,block=sessions_for_signals(market,execution,jan,signals,{})
        replay,stop=verified_replay(days,signals)
        out[name]={"candidateCount":len(candidates),"blocker":block or stop,
                   "verifiedSessions":len(replay[1])-1 if replay else 0,
                   "riskAccount":stats(replay[2]) if replay else None}
    print(json.dumps({"januaryDividendReplay":{"changed":True,"formal":False,"samePreheatWeights":True,
        "selectionReplacements":len(set(rosters["corrected"])-set(rosters["baseline"])),**out}}),flush=True)

if __name__=="__main__":
    fixtures()
    if len(sys.argv)>1:
        main(Path(sys.argv[1]))
