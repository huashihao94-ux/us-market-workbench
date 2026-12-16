"""Continuous 2014 A/B keeping post-halt execution and input ranks fixed."""
from collections import defaultdict
import json
from pathlib import Path
import sys
import pandas as pd
from smallcap_v2_account import Signal
from smallcap_v2_factors import candidate_scores, dynamic_weights, monthly_ic, select
from smallcap_v2_jan2014_pilot import SIGNAL
from smallcap_v2_jan_preheat_ab import matrix
from smallcap_v2_halt_fixed_roster import month_groups, sessions_for_signals, verified_replay, stats
from smallcap_v2_offline_audit import (archived_dividend_smoke, archived_universe_smoke,
    archived_volatility_smoke, archived_residual_inputs, real_financial_feature_smoke)
from smallcap_v2_preheat_dividend import evidence
from smallcap_v2_warmup import open_shards, listing_payload, archive_windows, positive

def research_months(market, execution, months):
    # Official SSE 2015 calendar plus September victory holiday.
    # https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/dealinstruc/closed/list/c/c_20160104_3979217.shtml
    # https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/dealinstruc/closed/list/c/c_20160104_3979337.shtml
    closed=(("20150101","20150103"),("20150218","20150224"),("20150405","20150406"),
            ("20150501","20150503"),("20150620","20150622"),("20150903","20150905"),("20151001","20151007"))
    official=[d for d in pd.bdate_range("2015-01-01","2015-12-31").strftime("%Y%m%d")
              if not any(lo<=d<=hi for lo,hi in closed)]
    calendars={}
    for db, eps in ((market,("daily","daily_basic","adj_factor")),(execution,("stk_limit","suspend_d"))):
        for ep in eps:
            values=[d for d, in db.execute("SELECT query_key FROM source_data WHERE endpoint=? AND query_key BETWEEN '20150101' AND '20151231' ORDER BY query_key",(ep,))]
            calendars[ep]=set(values) if len(values)==len(set(values)) else set()
    groups=defaultdict(list)
    for day in official:
        groups[day[:6]].append(day)
    blocked=None
    for key, days in groups.items():
        absent={ep:sum(d not in cal for d in days) for ep,cal in calendars.items() if any(d not in cal for d in days)}
        if absent:
            blocked={"month":key,"missingPartitions":absent}
            break
        months.append(days)
    print(json.dumps({"smallcapResearchCalendarGate":{"expected2015Sessions":len(official),
          "admitted2015Months":len(months)-12,"firstCalendarBlocker":blocked}}),flush=True)
    return months

def main(root, extend=False):
    variants=dict(zip(("legacyPreheat","correctedPreheat"),matrix(root)))
    if extend:
        variants={"correctedPreheat":variants["correctedPreheat"]}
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
    if extend:
        months=research_months(market,execution,months)
    plans={k:[] for k in variants}
    stamps=[]
    stamp=SIGNAL
    for days in months:
        t=pd.Timestamp(stamp)
        pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
        data=real_financial_feature_smoke(finance,market,pool=pool,signal=t.date())
        caps={k:mc for k,mc in zip(data.code,data.MC) if positive(mc)}
        data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,
                                     signal=t.date(),certified_stock_only=attested))
        data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=stamp))
        res,_=archived_residual_inputs(market,meta,set(data.code),mark=stamp,
                                      start=(pd.Period(t,freq="M")-36).start_time.strftime("%Y%m%d"))
        data["Jraw"]=data.code.map(res)
        ranked,_,_=candidate_scores(data)
        weights={}
        for name,ic in variants.items():
            w,info=dynamic_weights(ic,t.to_period("M"))
            weights[name]=info["finalWeights"]
            plans[name].append(Signal(stamp,days[0],tuple(select(ranked,w).code)))
        replacements=None
        if not extend:
            base,new=[set(plans[k][-1].stocks) for k in variants]
            replacements=len(new-base)
        row={"execution":days[0],"lastClose":days[-1],"replacements":replacements,"weights":weights}
        stamps.append(row)
        print(json.dumps({"annualPreheatSignal":row}),flush=True)
        if days is months[-1]:
            break
        codes=set(ranked.code)
        since=(t-pd.DateOffset(months=3)).strftime("%Y%m%d")
        labels,_=archive_windows(market,codes,days[0],days[-1],since,days)
        labels.update({c:-1. for c in codes if any(days[0]<d<=days[-1] for d in delist.get(c,()))})
        ic_next=monthly_ic(ranked,pd.Series(labels,dtype=float))
        month=pd.Timestamp(days[-1]).to_period("M")
        for ic in variants.values():
            ic.loc[month]=ic_next
        stamp=days[-1]
    n=sum(map(len,months))
    outputs={}
    for name,plan in plans.items():
        sessions,raw=sessions_for_signals(market,execution,months,plan,delist,reviewed=True)
        out,block=verified_replay(sessions,plan)
        if extend:
            n14=sum(map(len,months[:12]))
            verified=len(out[2])-1 if out else 0
            if verified>=n14:
                dd14=stats(out[2][:n14+1])
                full14=stats(out[1][:n14+1])
                if max(abs(dd14["netReturn"]-.5501355664754919),abs(full14["netReturn"]-.6289918406567061))>1e-9:
                    raise ValueError("continuous 2014 baseline failed to reproduce")
            outcome={"verifiedSessions":verified,"requestedSessions":n,"blocker":raw or block,
                     "admittedMonths":len(months),"omittedIncompleteFinancialRows":True,
                     "formal":False,"startingNewYearWithFreshCash":False}
            if out:
                outcome["full"]=stats(out[1])
                outcome["dynamic"]=stats(out[2])
                if verified>n14:
                    outcome["2015Prefix"]={k:out[i][-1]["nav"]/out[i][n14]["nav"]-1 for k,i in (("full",1),("dynamic",2))}
            print(json.dumps({"smallcapResearch2014Through2015":outcome}),flush=True)
            return
        if raw or block or not out or len(out[2])-1!=n:
            print(json.dumps({"annual2014PreheatIncomplete":{"variant":name,"blocker":raw or block,
                         "verifiedSessions":len(out[2])-1 if out else 0}}),flush=True)
            return
        outputs[name]=out
    report={}
    for name,out in outputs.items():
        report[name]={"full":stats(out[1]),"dynamic":stats(out[2]),
                      "januaryReturn":out[2][len(months[0])]["nav"]-1}
    old,new=report.values()
    for actual,target in ((old["dynamic"]["netReturn"],.561063060824484),
                          (old["full"]["netReturn"],.6535284301792288),
                          (old["januaryReturn"],.033269266972571376),
                          (new["januaryReturn"],.03124924653089911)):
        if abs(actual-target)>1e-9:
            raise ValueError("baseline annual or January experiment did not reproduce")
    monthly_full={name:1.0 for name in outputs}
    for i,row in enumerate(stamps):
        old_end=sum(map(len,months[:i]))
        new_end=old_end+len(months[i])
        row["dynamicMonthly"]={k:o[2][new_end]["nav"]/o[2][old_end]["nav"]-1 for k,o in outputs.items()}
        row["fullMonthly"]={}
        row["fullYearToDate"]={}
        for name,o in outputs.items():
            prev, next_nav=o[1][old_end]["nav"],o[1][new_end]["nav"]
            if not (prev>0 and next_nav>0):
                raise ValueError("nonpositive NAV in monthly reconciliation")
            ret=next_nav/prev-1
            monthly_full[name]*=1+ret
            row["fullMonthly"][name]=ret
            row["fullYearToDate"][name]=next_nav/o[1][0]["nav"]-1
        row["target"]={k:o[0][i]["officialTarget"] for k,o in outputs.items()}
    for name,total in monthly_full.items():
        if abs(total-1-report[name]["full"]["netReturn"])>1e-10:
            raise ValueError("monthly full account returns do not reconcile with annual NAV")
    print(json.dumps({"annual2014PreheatAB":{"sessions":n,"formal":False,"rebalanceCount":len(months),
                  "annual":report,"months":stamps}}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),extend=True)
