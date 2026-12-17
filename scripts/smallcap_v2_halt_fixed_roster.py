"""Continuous 2014 research replay, published author annual benchmark as a comparison."""
from collections import defaultdict
from pathlib import Path
import json
import hashlib
import os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import re
import sys

import pandas as pd
from smallcap_v2_halt_semantics_audit import classify, fixtures as halt_fixtures
from smallcap_v2_account import Mark, Session, Signal, direction, replay_both
from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, dynamic_weights, monthly_ic, select
from smallcap_v2_jan2014_pilot import PREHEAT, SIGNAL, partition
from smallcap_v2_offline_audit import (
    archived_dividend_smoke, archived_universe_smoke, archived_volatility_smoke,
    archived_residual_inputs, real_financial_feature_smoke,
)
from smallcap_v2_warmup import archive_windows, listing_payload, open_shards, positive

# https://english.sse.com.cn/news/newsrelease/c/4947513.shtml
HOLIDAYS=(
 ("20140101","20140101"),("20140131","20140206"),("20140407","20140407"),
 ("20140501","20140503"),("20140602","20140602"),("20140908","20140908"),
 ("20141001","20141007"),
)
AUTHOR={"volatilityControl":.643,"fullStock":.695}


def month_groups(db):
    weekdays=pd.bdate_range("2014-01-01","2014-12-31").strftime("%Y%m%d")
    days=[d for d in weekdays if not any(a<=d<=b for a,b in HOLIDAYS)]
    for ep in ("daily","adj_factor","daily_basic"):
        archived=[d for d, in db.execute(
            "SELECT query_key FROM source_data WHERE endpoint=? AND query_key BETWEEN '20140101' AND '20141231' ORDER BY query_key",
            (ep,))]
        if archived!=days:
            raise ValueError("calendar_mismatch_"+ep)
    bymonth=defaultdict(list)
    for d in days:
        bymonth[d[:6]].append(d)
    return list(bymonth.values())


def derive_selections(market,finance,dividend,meta,months,delist,certified):
    sig=SIGNAL
    initial=pd.DataFrame(PREHEAT,index=pd.period_range("2013-01","2013-12",freq="M"),columns=FIVE)
    ic={name:initial.copy() for name in ("baseline","corrected")}
    paths={name:[] for name in ic}
    comparison=[]
    for days in months:
        signal=pd.to_datetime(sig,format="%Y%m%d")
        pool=archived_universe_smoke(market,meta,mark=sig,for_candidates=True)
        data=real_financial_feature_smoke(finance,market,pool=pool,signal=signal.date())
        caps={code:mc for code,mc in zip(data.code,data.MC) if positive(mc)}
        values={"baseline":archived_dividend_smoke(market,dividend,caps=caps,signal=signal.date()),
                "corrected":archived_dividend_smoke(market,dividend,caps=caps,signal=signal.date(),
                    certified_stock_only=certified)}
        if any(values["corrected"].get(t)!=v for t,v in values["baseline"].items()):
            raise ValueError("new evidence changed a known cash yield")
        data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=sig))
        start=(pd.Period(signal,freq="M")-36).start_time.strftime("%Y%m%d")
        j,_=archived_residual_inputs(market,meta,set(data.code),mark=sig,start=start)
        data["Jraw"]=data.code.map(j)
        ranks={}
        weights={}
        for name,v in values.items():
            data["D"]=data.code.map(v)
            r,_,_=candidate_scores(data)
            ranks[name]=r
            w,_=dynamic_weights(ic[name],pd.Period(signal,freq="M"))
            weights[name]=w
            paths[name].append(Signal(sig,days[0],tuple(select(r,w).code)))
        replacements=len(set(paths["corrected"][-1].stocks)-set(paths["baseline"][-1].stocks))
        row={"entry":days[0],"baselineCandidates":len(ranks["baseline"]),"correctedCandidates":len(ranks["corrected"]),
             "newUsableDividendYields":len(set(values["corrected"])-set(values["baseline"])),
             "targetReplacements":replacements}
        comparison.append(row)
        print(json.dumps({"pairedDividendSignal":row}),flush=True)
        if days is months[-1]:
            break
        first=(signal-pd.DateOffset(months=3)).strftime("%Y%m%d")
        union=set().union(*(set(r.code) for r in ranks.values()))
        y,_=archive_windows(market,union,days[0],days[-1],first,days)
        y.update({code:-1. for code in union if any(days[0]<d<=days[-1] for d in delist.get(code,()))})
        label=pd.Period(pd.to_datetime(days[-1],format="%Y%m%d"),freq="M")
        for name,r in ranks.items():
            ic[name].loc[label]=monthly_ic(r,pd.Series(y,dtype=float))
        sig=days[-1]
    return paths,comparison


def seed_initial_basis(market, signal, names):
    """Search backwards for the last valid same-code adjusted quote, not a fixed day."""
    remaining=set(names)
    result={}
    days=[d for d, in market.execute(
        "SELECT query_key FROM source_data WHERE endpoint='daily' AND query_key<=? ORDER BY query_key DESC",(signal,))]
    if len(days)!=len(set(days)):
        raise ValueError("duplicate prior quote partition")
    for day in days:
        if not remaining:
            break
        quotes=partition(market,"daily",day)
        factors=partition(market,"adj_factor",day)
        for code in sorted(remaining & quotes.keys() & factors.keys()):
            row=quotes[code]
            px,af=row.get("close"),factors[code].get("adj_factor")
            if positive(px) and positive(af) and positive(row.get("vol")):
                result[code]=px*af
        remaining-=result.keys()
    return result

def sessions_for_signals(market,execution,months,signals,listing,reviewed=False,strict_initial_basis=False):
    names=set().union(*(set(s.stocks) for s in signals))
    start=partition(market,"daily",SIGNAL)
    factors=partition(market,"adj_factor",SIGNAL)
    basis={}
    for code in names:
        px,af=start.get(code,{}).get("close"),factors.get(code,{}).get("adj_factor")
        if positive(px) and positive(af):
            basis[code]=px*af
    if strict_initial_basis:
        # The initial cash account has no holdings yet. Retain historical
        # quote basis for pending orders; a verified halt must not block replay.
        initial=set(signals[0].stocks)
        basis.update(seed_initial_basis(market,SIGNAL,initial))
        print(json.dumps({"initialExecutionBasisAudit":{"initialTargets":len(initial),
              "priorValidBasis":len(initial & basis.keys()),
              "missingPriorBasis":len(initial-basis.keys())}}),flush=True)
    sessions=[Session(SIGNAL,{})]
    known_block=None
    flat=[d for m in months for d in m]
    exits=defaultdict(set)
    for name in names:
        for stamp in listing.get(name,()):
            closing=next((d for d in flat if d>=stamp),None)
            if SIGNAL<stamp and closing is not None:
                exits[closing].add(name)
    for day in flat:
        try:
            q=partition(market,"daily",day)
            a=partition(market,"adj_factor",day)
            limits=partition(execution,"stk_limit",day)
            halted=partition(execution,"suspend_d",day)
            if reviewed and halted:
                raw,=execution.execute("SELECT raw FROM source_data WHERE endpoint='suspend_d' AND query_key=?",(day,)).fetchone()
                info=defaultdict(list)
                for row in json.loads(raw):
                    if row["ts_code"] in names:
                        info[row["ts_code"]].append(row)
                for code,events in info.items():
                    quote=q.get(code,{})
                    if (classify(events) in {"same_day_resume","intraday_end_before_close"}
                        and positive(quote.get("close")) and positive(quote.get("vol"))
                        and positive(a.get(code,{}).get("adj_factor"))):
                        halted.remove(code)
        except ValueError as exc:
            known_block={"date":day,"reason":str(exc)}
            break
        marks={}
        for code in names:
            o=q.get(code,{})
            close,factor=o.get("close"),a.get(code,{}).get("adj_factor")
            quoted=positive(close) and positive(factor) and positive(o.get("vol"))
            prev=basis.get(code)
            if not quoted:
                if (strict_initial_basis and (not o or not positive(close) or not positive(o.get("vol")))) or (code in halted and prev and not positive(o.get("vol"))):
                    marks[code]=Mark(1.,False,False)
                continue
            px=close*factor
            basis[code]=px
            if prev is None:
                if strict_initial_basis:
                    # First valid quote establishes basis; no return and no buy
                    # until a prior valid adjusted quote is available (PDF 12.2–12.3).
                    marks[code]=Mark(1.,False,False)
                continue
            if code in halted:
                marks[code]=Mark(px/prev,False,False)
                continue
            up,dn=[limits.get(code,{}).get(k) for k in ("up_limit","down_limit")]
            pc=o.get("pre_close")
            if (positive(up) and positive(dn)) or positive(pc):
                buy,sell=direction(close,pc,up,dn,None,True,False,True,day)
                marks[code]=Mark(px/prev,buy,sell)
        sessions.append(Session(day,marks,frozenset(exits.get(day,()))))
    return sessions,known_block


def verified_replay(sessions,signals):
    cutoff=sessions[-1].date
    keep=[s for s in signals if s.execution<=cutoff]
    if not keep:
        return None, {"date":cutoff,"reason":"no_execution_session_ready"}
    try:
        return replay_both(sessions,keep),None
    except ValueError as exc:
        # Redact securities from diagnostics and only return the exact
        # continuous verified prefix, not a date-filtered stitched result.
        m=re.fullmatch(r"Unverified valuation or trading state: (\d{8}) \S+",str(exc))
        if not m:
            raise
        block=m.group(1)
        prior=[d for d in sessions if d.date<block]
        keep=[s for s in keep if s.execution<block]
        return (replay_both(prior,keep) if keep else None),{"date":block,"reason":"unverified_execution_or_mark"}


def stats(rows):
    peak=1.
    dd=0.
    for r in rows:
        peak=max(peak,r["nav"])
        dd=min(dd,r["nav"]/peak-1.)
    return {"netReturn":rows[-1]["nav"]-1,"maxDrawdown":dd,
            "feesPerUnit":sum(r["fees"] for r in rows),"lastClose":rows[-1]["date"]}



def inferred_fill_events(sessions, rows):
    """Recover fills from marked beginning holdings versus end holdings."""
    events={}
    for i,(session,row) in enumerate(zip(sessions,rows)):
        if i==0:
            continue
        prior=rows[i-1]["holdings"]
        end=row["holdings"]
        daily=[0.,0.]
        for code in set(prior)|set(end):
            before=0.
            if code in prior and code not in session.delistings:
                before=prior[code]*session.marks[code].gross_return
            delta=end.get(code,0.)-before
            if abs(delta)>1e-12:
                events[(session.date,code,"buy" if delta>0 else "sell")]=abs(delta)
                daily[0 if delta>0 else 1]+=abs(delta)
        if abs(daily[0]-row["bought"])>1e-9 or abs(daily[1]-row["sold"])>1e-9:
            raise ValueError("inferred fills do not reconcile with audited buy and sell totals")
    return events


def main(root):
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    execution=open_shards(root,"execution_2014")
    meta=root/"metadata.enc.json"
    delist=defaultdict(set)
    for row in listing_payload(meta):
        if row.get("delist_date") and row.get("ts_code"):
            delist[row["ts_code"]].add(row["delist_date"])
    blob=(root/"sina-verified-dividend.enc").read_bytes()
    key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    evidence=json.loads(AESGCM(key).decrypt(blob[:12],blob[12:],b"sina-verified-dividend-v1"))
    if evidence.get("source")!="Sina" or evidence.get("treatment")!="stock_only" or evidence.get("signal")!=SIGNAL:
        raise ValueError("incorrect dividend correction artifact")
    certified=frozenset(tuple(row) for row in evidence["identities"])
    if len(certified)!=15 or len({row[0] for row in certified})!=15 or any(
        len(row)!=5 or not row[3] or not "20121231"<row[3]<=SIGNAL for row in certified):
        raise ValueError("unexpected correction scope")
    groups=month_groups(market)
    expected=sum(map(len,groups))
    paths,comparison=derive_selections(market,finance,dividend,meta,groups,delist,certified)
    signals=paths["corrected"]
    halt_tests=halt_fixtures()
    outputs={}
    series={}
    for name,reviewed in (("legacy",False),("reviewed",True)):
        sessions,raw_block=sessions_for_signals(market,execution,groups,signals,delist,reviewed=reviewed)
        out,account_block=verified_replay(sessions,signals)
        if not out or len(out[1])-1!=expected or account_block or raw_block:
            print(json.dumps({"fixedRoster2014HaltIncomplete":{"variant":name,
                "blocker":account_block or raw_block,"sessions":len(out[1])-1 if out else 0}}),flush=True)
            return
        outputs[name]=out
        series[name]=sessions
    baseline=outputs["legacy"]
    if abs(stats(baseline[2])["netReturn"]-.5689435027693031)>1e-9 or abs(stats(baseline[1])["netReturn"]-.6606116394631281)>1e-9:
        raise ValueError("legacy comparison does not reproduce prior same-roster control")
    report={}
    for i,account in enumerate(("fullStock","volatilityControl"),1):
        old,new=[inferred_fill_events(series[n],outputs[n][i]) for n in ("legacy","reviewed")]
        added=new.keys()-old.keys()
        removed=old.keys()-new.keys()
        shifted={key for key in old.keys()&new.keys() if abs(old[key]-new[key])>1e-9}
        dates=sorted({t[0] for t in added|removed|shifted})
        before,after=[stats(outputs[n][i]) for n in ("legacy","reviewed")]
        report[account]={"legacy":before,"reviewed":after,
           "differencePercentagePoints":100*(after["netReturn"]-before["netReturn"]),
           "addedDaySecuritySideFillEvents":len(added),"removedDaySecuritySideFillEvents":len(removed),
           "commonFillEventsWithAmountChanged":len(shifted),"firstChangedDay":dates[0] if dates else None}
    rebased=[
        {"execution":a["execution"],"legacy":a["officialTarget"],"reviewed":b["officialTarget"]}
        for a,b in zip(outputs["legacy"][0],outputs["reviewed"][0])
        if a["officialTarget"]!=b["officialTarget"]
    ]
    print(json.dumps({"fixedRoster2014HaltAttribution":{"formal":False,"sessions":expected,
        "sameMonthlyLists":True,"samePricesAndFees":True,"fixtureTests":halt_tests,
        "changedRiskTargets":rebased,"report":report}}),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
