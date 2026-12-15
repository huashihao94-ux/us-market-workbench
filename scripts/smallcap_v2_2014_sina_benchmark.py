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


def sessions_for_signals(market,execution,months,signals,listing):
    names=set().union(*(set(s.stocks) for s in signals))
    start=partition(market,"daily",SIGNAL)
    factors=partition(market,"adj_factor",SIGNAL)
    basis={}
    for code in names:
        px,af=start.get(code,{}).get("close"),factors.get(code,{}).get("adj_factor")
        if positive(px) and positive(af):
            basis[code]=px*af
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
                if code in halted and prev and not positive(o.get("vol")):
                    marks[code]=Mark(1.,False,False)
                continue
            px=close*factor
            basis[code]=px
            if prev is None:
                continue
            if code in halted:
                marks[code]=Mark(px/prev,False,False)
                continue
            up,dn=[limits.get(code,{}).get(k) for k in ("up_limit","down_limit")]
            pc=o.get("pre_close")
            if positive(up) and positive(dn) and up>=dn and positive(pc):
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
    outputs={}
    for name,signals in paths.items():
        sessions,raw_block=sessions_for_signals(market,execution,groups,signals,delist)
        out,account_block=verified_replay(sessions,signals)
        if not out or len(out[1])-1!=expected or account_block or raw_block:
            print(json.dumps({"pairedDividendAttributionIncomplete":{"variant":name,
                "blocker":account_block or raw_block,"sessions":len(out[1])-1 if out else 0}}),flush=True)
            return
        outputs[name]=out
    for idx,days in enumerate(groups):
        first=sum(len(d) for d in groups[:idx])
        last=first+len(days)
        row=comparison[idx]
        row["riskTarget"]={name:out[0][idx]["officialTarget"] for name,out in outputs.items()}
        row["feeAfterRiskReturn"]={name:out[2][last]["nav"]/out[2][first]["nav"]-1 for name,out in outputs.items()}
        row["riskReturnDifferencePercentagePoints"]=100*(row["feeAfterRiskReturn"]["corrected"]-row["feeAfterRiskReturn"]["baseline"])
    report={name:{"fullStock":stats(out[1]),"volatilityControl":stats(out[2])} for name,out in outputs.items()}
    print(json.dumps({"pairedDividend2014Attribution":{"formal":False,"sourceArchiveModified":False,
        "sessions":expected,"sameInputArchives":True,"monthly":comparison,"results":report}}),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
