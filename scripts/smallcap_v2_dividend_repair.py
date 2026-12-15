"""Recompute first A-share rebalance with explicitly resolved cash terms only."""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import sys

import pandas as pd
from smallcap_v2_2014_benchmark import month_groups, sessions_for_signals, stats, verified_replay
from smallcap_v2_account import Mark, Session, Signal, direction
from smallcap_v2_dividend_audit import term_failures
from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, dynamic_weights, select
from smallcap_v2_jan2014_pilot import ENTRY, PREHEAT, SIGNAL, partition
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

def entry_evidence(market, execution, picks, entry_marks, original):
    close0=partition(market,"daily",SIGNAL)
    adj0=partition(market,"adj_factor",SIGNAL)
    close1=partition(market,"daily",ENTRY)
    adj1=partition(market,"adj_factor",ENTRY)
    limits=partition(execution,"stk_limit",ENTRY)
    halts=partition(execution,"suspend_d",ENTRY)
    flags=Counter()
    for code in set(picks)-set(entry_marks):
        flags["targetWithMissingEntryMark"]+=1
        flags["newTargetWithMissingEntryMark"]+=int(code not in original)
        q0,q1=close0.get(code,{}),close1.get(code,{})
        lim=limits.get(code,{})
        checks={
            "missingSignalClose":not positive(q0.get("close")),
            "missingSignalAdjustment":not positive(adj0.get(code,{}).get("adj_factor")),
            "missingEntryClose":not positive(q1.get("close")),
            "missingEntryVolume":not positive(q1.get("vol")),
            "missingEntryAdjustment":not positive(adj1.get(code,{}).get("adj_factor")),
            "missingEntryPrevClose":not positive(q1.get("pre_close")),
            "missingEntryLimitRow":not lim,
            "invalidEntryLimitValues":bool(lim) and (
                not positive(lim.get("up_limit")) or not positive(lim.get("down_limit")) or
                (positive(lim.get("up_limit")) and positive(lim.get("down_limit")) and lim["up_limit"]<lim["down_limit"])),
            "hasExplicitSuspension":code in halts,
        }
        for name,flag in checks.items():
            flags[name]+=int(flag)
    return dict(flags)


def carry_verified_initial_halt(market, execution, sessions, picks, original, archived_dates):
    """Never buy while halted. Only bridge first reopening from a dated real close."""
    if len(sessions)<2:
        return sessions,{}
    targets=set(picks)-set(original)-set(sessions[1].marks)
    targets &= partition(execution,"suspend_d",ENTRY)
    if not targets:
        return sessions,{}
    historical=[d for d in archived_dates if d<=SIGNAL][-60:]
    bases={}
    basis_count=0
    for code in targets:
        # The adjustment factor on every intervening date must match the
        # last real traded close; a missing session or corporate action blocks.
        factor0=partition(market,"adj_factor",SIGNAL).get(code,{}).get("adj_factor")
        if not positive(factor0):
            continue
        for day in reversed(historical):
            q=partition(market,"daily",day).get(code,{})
            a=partition(market,"adj_factor",day).get(code,{}).get("adj_factor")
            if not positive(a) or not math.isclose(a,factor0,rel_tol=0,abs_tol=1e-8):
                break
            if positive(q.get("vol")):
                if positive(q.get("close")):
                    bases[code]=a*q["close"]
                    basis_count+=1
                break
    fixed=[sessions[0]]
    success=Counter(exactInitialHaltTargets=len(targets),verifiedLastRealClose=basis_count)
    still_pending=set(bases)
    for old in sessions[1:]:
        marks=dict(old.marks)
        day=old.date
        for code in set(still_pending):
            q=partition(market,"daily",day).get(code,{})
            a=partition(market,"adj_factor",day).get(code,{}).get("adj_factor")
            halted=code in partition(execution,"suspend_d",day)
            if halted and not positive(q.get("vol")):
                if positive(a) and math.isclose(
                    a,partition(market,"adj_factor",SIGNAL).get(code,{}).get("adj_factor"),
                    rel_tol=0,abs_tol=1e-8):
                    marks[code]=Mark(1.,False,False)
                    success["haltedNoBuyMarks"]+=1
                else:
                    still_pending.remove(code)
                continue
            still_pending.remove(code)
            if halted or not all(positive(v) for v in (a,q.get("close"),q.get("pre_close"),q.get("vol"))):
                continue
            lim=partition(execution,"stk_limit",day).get(code,{})
            up,dn=lim.get("up_limit"),lim.get("down_limit")
            if positive(up) and positive(dn) and up>=dn:
                buy,sell=direction(q["close"],q["pre_close"],up,dn,None,True,False,True,day)
                marks[code]=Mark(q["close"]*a/bases[code],buy,sell)
                success["verifiedReopenMarks"]+=1
        fixed.append(Session(day,marks,old.delistings))
    return fixed,dict(success)


def main(root):
    from smallcap_v2_dividend_audit import state
    from smallcap_v2_warmup import official_session_days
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
    # Isolated counterfactual only: never modify archives or production yields.
    # Restore the known positive cash terms if the 15 doubtful events are treated
    # as noncash. A separate cohort uses full price coverage and no observed
    # corporate-action marks. The 83 uncertain historical paths are not imputed.
    observed_events=set()
    for raw, in archive.execute("SELECT raw FROM source_data WHERE endpoint='dividend' AND query_key>? AND query_key<=?",("20121231",SIGNAL)):
        observed_events.update(row["ts_code"] for row in json.loads(raw))
    silent=missing-observed_events
    history=defaultdict(dict)
    for ep,day,raw,n in market.execute("""SELECT endpoint,query_key,raw,rows FROM source_data
      WHERE endpoint IN ('daily','adj_factor') AND query_key BETWEEN '20121231' AND '20131231'"""):
        rows=json.loads(raw)
        if len(rows)!=n or ep in history[day]:
            raise ValueError("invalid price evidence")
        history[day][ep]={row["ts_code"]:(row if ep=="daily" else row.get("adj_factor"))
                          for row in rows if row["ts_code"] in silent}
    days=[d for d in official_session_days() if "20121231"<=d<=SIGNAL]
    if set(days)!=set(history) or any(set(v)!={"daily","adj_factor"} for v in history.values()):
        raise ValueError("incomplete evidence calendar")
    inputs={d:(history[d]["daily"],history[d]["adj_factor"]) for d in days}
    no_observed_change={code for code in silent if not any(state(days,inputs,code).values())}
    if len(no_observed_change)!=99 or len(missing)!=197:
        raise ValueError("counterfactual population disagrees with original audit")
    pure_stock_case=archived_dividend_smoke(market,archive,caps=caps,signal=stamp,
        certified_stock_only={identity(row) for rows in focus.values() for row in rows})
    quiet_case={**known,**dict.fromkeys(no_observed_change,0.)}
    combined={**pure_stock_case,**dict.fromkeys(no_observed_change,0.)}
    scenarios=(("baseline",known),("assume15StockOnly",pure_stock_case),
               ("assume99SilentNoCash",quiet_case),("combineBoth",combined))
    print(json.dumps({"januaryDividendSensitivityCohorts":{"stockOnlyAssumption":len(focus),
        "silentNoCashAssumption":len(no_observed_change),"remainingUntouched":83,
        "formal":False,"sourceDataChanged":False}}),flush=True)
    data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=SIGNAL))
    j,_=archived_residual_inputs(market,meta,set(data.code),mark=SIGNAL,start="20101201")
    data["Jraw"]=data.code.map(j)
    w,_=dynamic_weights(pd.DataFrame(PREHEAT,index=pd.period_range("2013-01",periods=12,freq="M"),columns=FIVE),"2013-12")
    out={}
    rosters={}
    jan=month_groups(market)[:1]
    for name,divs in scenarios:
        data["D"]=data.code.map(divs)
        candidates,_,_=candidate_scores(data)
        picks=tuple(select(candidates,w).code)
        rosters[name]=picks
        signals=[Signal(SIGNAL,ENTRY,picks)]
        days,block=sessions_for_signals(market,execution,jan,signals,{})
        first_marks=days[1].marks if len(days)>1 else {}
        entry_checks=entry_evidence(market,execution,picks,first_marks,rosters["baseline"])
        days,halt_audit=carry_verified_initial_halt(market,execution,days,picks,rosters["baseline"],official_session_days())
        replay,stop=verified_replay(days,signals)
        out[name]={"haltCarryEvidence":halt_audit,"entryEvidenceMissingReasons":entry_checks,"candidateCount":len(candidates),"blocker":block or stop,
                   "verifiedSessions":len(replay[1])-1 if replay else 0,
                   "riskAccount":stats(replay[2]) if replay else None}
    base=out["baseline"]
    if base["verifiedSessions"]!=21 or not math.isclose(base["riskAccount"]["netReturn"],0.033269266973,abs_tol=1e-10):
        raise ValueError("controlled baseline must match the published January result")
    for name in out:
        out[name]["selectionReplacements"]=len(set(rosters[name])-set(rosters["baseline"]))
        if out[name]["verifiedSessions"]==21:
            out[name]["netDifferencePercentagePoints"]=100*(out[name]["riskAccount"]["netReturn"]-base["riskAccount"]["netReturn"])
    print(json.dumps({"januaryDividendSensitivity":{"formal":False,"samePreheatWeights":True,
        "sameExecutionRules":True,"actualRepairCount":0,**out}}),flush=True)

if __name__=="__main__":
    fixtures()
    if len(sys.argv)>1:
        main(Path(sys.argv[1]))
