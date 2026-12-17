"""Yearly independent signal calculation; one continuous account in final stage.
No change to author factors, no inferred zero returns, no public security rows.
Research-only until historical source identity, disclosure and dividends are certified.
"""
import hashlib,json,os,sys
from pathlib import Path
import numpy as np
import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_2024_minimal_research import shard,panel,metadata,scores,research_ic_labels,period_stats
from smallcap_v2_factors import FIVE,REQUIRED,monthly_ic,dynamic_weights,select
from smallcap_v2_account import Signal,replay_both
import smallcap_v2_halt_fixed_roster as execution_engine
from tushare_data_center import query

MARKET=("2007-2013","2014-2016","2017-2021","2022-2026")
FIN=("2007-2011","2012-2016","2017-2021","2022-2026")
EXEC=("2014-2016","2017-2021","2022-2026")
def overlaps(parts,lo,hi):
    return tuple(p for p in parts if int(p[:4])<=hi and int(p[-4:])>=lo)
def window(year):
    start=pd.Period(f"{year-1}-12",freq="M")
    end=pd.Period(f"{year}-"+("11" if year==2026 else "12"),freq="M")
    return (start-37).start_time.strftime("%Y%m%d"),end.end_time.strftime("%Y%m%d")
def required(year):
    low,high=window(year)
    return {"market":overlaps(MARKET,int(low[:4]),year),
            "finance":overlaps(FIN,year-6,year),"dividend":overlaps(FIN,year-2,year)}
def calendar(market,lo,hi,root):
    cache=root/"official-calendar.json"
    if cache.is_file():
        obj=json.loads(cache.read_text())
        if obj["exchange"]!="SSE" or obj["start"]>lo or obj["end"]<hi:
            raise ValueError("official calendar cache does not span requested window")
        dates=[d for d in obj["dates"] if lo<=d<=hi]
    else:
        official=query(os.environ["TUSHARE_TOKEN"],"trade_cal",exchange="SSE",
                       start_date=lo,end_date=hi,is_open="1",fields="cal_date,is_open")
        if not (official.is_open.astype(str)=="1").all(): raise ValueError("invalid open-date flag")
        dates=sorted(official.cal_date.astype(str).tolist())
    if not dates or dates!=sorted(set(dates)) or len(dates)>=6000:
        raise ValueError("invalid reference exchange calendar")
    groups={}
    for ep in ("daily","adj_factor","daily_basic"):
        actual=[d for d, in market.execute("SELECT query_key FROM raw_source_data WHERE endpoint=? AND query_key BETWEEN ? AND ? ORDER BY query_key",(ep,lo,hi))]
        if actual!=dates:
            print(json.dumps({"fullV2CalendarGap":{"endpoint":ep,"missing":len(set(dates)-set(actual)),
                   "extra":len(set(actual)-set(dates)),"duplicate":len(actual)-len(set(actual))}}),flush=True)
            raise ValueError("archive differs from reference exchange calendar")
    for d in dates:groups.setdefault(d[:6],[]).append(d)
    return groups
def seal(path,obj):
    nonce=os.urandom(12);key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    path.write_bytes(nonce+AESGCM(key).encrypt(nonce,json.dumps(obj,allow_nan=False,separators=(",",":")).encode(),b"v2-year-signal-v1"))
def unseal(path):
    blob=path.read_bytes();key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    return json.loads(AESGCM(key).decrypt(blob[:12],blob[12:],b"v2-year-signal-v1"))
def prepare(root,year,out):
    lo,hi=window(year);p=required(year)
    market=shard(root,"market",p["market"]);fin=shard(root,"finance",p["finance"]);div=shard(root,"dividend",p["dividend"])
    groups=calendar(market,lo,hi,root)
    seed_file=root/"history-seeds.enc"
    seed=unseal(seed_file)["years"][str(year)] if seed_file.is_file() else None
    meta=metadata(root)
    from smallcap_v2_industry_overlay import load_verified_industry
    author_baseline=os.getenv("V2_AUTHOR_BASELINE")=="1"
    industry_overlay={} if author_baseline else load_verified_industry(root)
    members,explain,delists,daily=panel(market,meta,lo,hi,seed=seed,industry_overlay=industry_overlay)
    from smallcap_v2_dividend_certificate import certified_codes
    dividend_codes=certified_codes(root,meta) if (root/"dividend-evidence.enc").is_file() else set()
    from smallcap_v2_verified_stock_overlay import load_stock_only
    stock_only=load_stock_only(root,div)
    records=[]
    for month in pd.period_range(f"{year}-01",f"{year}-"+("11" if year==2026 else "12"),freq="M"):
        m=month.strftime("%Y%m");sig=groups[(month-1).strftime("%Y%m")][-1];days=groups[m]
        ranks,complete,audit=scores(market,fin,div,members,explain,sig,daily=daily,certified_dividend_codes=dividend_codes,certified_stock_only=stock_only,author_baseline=author_baseline)
        g=research_ic_labels(daily,days[0],days[-1],ranks.code,delists)
        ic=monthly_ic(ranks,g)
        row={"month":m,"signal":sig,"days":days,"ranks":ranks[["code",*FIVE,"S"]].to_dict("records"),
             "ic":{k:float(ic[k]) if np.isfinite(ic[k]) else None for k in FIVE}}
        records.append(row)
        stats={"month":m,"universe":len(members(sig)),"small":int(members(sig).size_group.eq("small").sum()),
               "noIndustryInSmall":int(members(sig).loc[members(sig).size_group.eq("small"),"industry"].isna().sum()),
               "noMarketCap":int(members(sig).MC.isna().sum()),"financialAndDividendComplete":int(audit["complete"]),
               "candidates":len(ranks),"validICLabels":int(g.notna().sum()),"finiteIC":int(ic.notna().sum()),
               "industryNeutralCandidateRanks":int(ranks.S.eq(.5).sum())}
        print(json.dumps({"fullV2SignalPrepared":stats}),flush=True)
    seal(out,{"year":year,"records":records})
def replay(root,signal_dir):
    last_year=int(os.environ.get("V2_REPLAY_END_YEAR","2026"))
    if not 2014<=last_year<=2026:raise ValueError("invalid replay cutoff")
    end_month=f"{last_year}-"+("11" if last_year==2026 else "12")
    records=[]
    for year in range(2013,last_year+1):
        a=unseal(signal_dir/f"year-{year}.enc")
        if a["year"]!=year:raise ValueError("wrong signal artifact year")
        records.extend(a["records"])
    expected=[m.strftime("%Y%m") for m in pd.period_range("2013-01",end_month,freq="M")]
    if [x["month"] for x in records]!=expected:raise ValueError("noncontiguous monthly signal artifacts")
    market=shard(root,"market",overlaps(MARKET,2007,last_year));execution=shard(root,"execution",overlaps(EXEC,2014,last_year))
    _,_,delists,_unused=({}, {}, {}, None)
    from collections import defaultdict
    from smallcap_v2_2024_minimal_research import lift,present
    delists=defaultdict(set)
    for x in metadata(root)["listing"]:
        if x.get("ts_code") and present(x.get("delist_date")):delists[lift(x["ts_code"])].add(x["delist_date"])
    ic=pd.DataFrame(columns=FIVE,dtype=float);plans=[];months=[]
    for x in records:
        m=pd.Period(x["month"][:4]+"-"+x["month"][4:],freq="M")
        if m.year>=2014:
            w,info=dynamic_weights(ic,m-1)
            r=pd.DataFrame(x["ranks"])
            plans.append(Signal(x["signal"],x["days"][0],tuple(select(r,w).code)))
            months.append(x["days"])
            print(json.dumps({"fullV2MonthlyPlan":{"month":x["month"],"fallback":info["fallback"],"weights":info["finalWeights"]}}),flush=True)
        ic.loc[m]=pd.Series(x["ic"],dtype=float)
    execution_engine.SIGNAL=plans[0].date
    sessions,block=execution_engine.sessions_for_signals(market,execution,months,plans,delists,reviewed=True,strict_initial_basis=True)
    if block:
        print(json.dumps({"fullV2ReplayBlocked":block}),flush=True);raise SystemExit(1)
    try:
        monthly,full,risk=replay_both(sessions,plans)
    except ValueError as exc:
        import re
        m=re.fullmatch(r"Unverified valuation or trading state: (\d{8}) \S+",str(exc))
        if m:
            print(json.dumps({"fullV2ReplayBlocked":{"date":m.group(1),"reason":"unverified_execution_or_mark"}}),flush=True)
            raise SystemExit(1)
        raise
    def yearly(rows):
        result={};base=rows[0]["date"]
        for y in range(2014,last_year+1):
            end=max(r["date"] for r in rows if r["date"].startswith(str(y)))
            result[str(y)]=period_stats(rows,base,end);base=end
        return result
    if len(monthly)!=len(expected)-12 or len(risk)!=len(full) or len(full)!=1+sum(map(len,months)):
        raise ValueError("incomplete account or duplicated signal")
    def audit(rows):
        import math
        nav=1.;peak=1.;dd=0.;peakday=rows[0]["date"];span=None
        for r in rows:
            nav*=1+r["dailyReturn"]
            if not math.isclose(nav,r["nav"],rel_tol=1e-9) or not math.isclose(r["cash"]+sum(r["holdings"].values()),nav,rel_tol=1e-9):
                raise ValueError("NAV reconciliation failed")
            if nav>peak: peak,peakday=nav,r["date"]
            if nav/peak-1<dd: dd,span=nav/peak-1,[peakday,r["date"]]
        rr=np.asarray([x["dailyReturn"] for x in rows[1:]],dtype=float)
        years=((pd.Timestamp(rows[-1]["date"])-pd.Timestamp(rows[1]["date"])).days+1)/365.2425
        return {"annualizedReturn":nav**(1/years)-1,"annualizedVolatility":float(rr.std(ddof=1)*np.sqrt(252)),
                "annualizedSharpe":float(rr.mean()/rr.std(ddof=1)*np.sqrt(252)) if rr.std(ddof=1)>0 else None,"totalReturn":nav-1,"maxDrawdown":dd,"peakTrough":span,"sessions":len(rows)-1,
                "nonRebalanceDaysWithFills":sum(bool(x["bought"] or x["sold"]) and x["date"] not in {p.execution for p in plans} for x in rows)}
    # Diagnose the author's longest drawdown using same dates and daily ledger.
    if last_year>=2018:
        dates={r["date"]:i for i,r in enumerate(full)}
        results=[]
        for m in monthly:
            d=m["signal"]; e=m["execution"]
            if not "20161001"<=e<="20181231":continue
            i=dates[d]; j=max(k for k,r in enumerate(full) if r["date"][:6]==e[:6])
            v=float(np.std([r["dailyReturn"] for r in full[i-59:i+1]],ddof=1)*np.sqrt(252))
            expected_target=float(np.floor(10*np.clip(.15/v,.2,1)+.5)/10) if v else 1.
            if abs(v-m["annualizedVolatility"])>1e-12 or expected_target!=m["officialTarget"]:
                raise ValueError("independent volatility target disagreement")
            exact=period_stats(risk,d,full[j]["date"])
            ideal=sum(full[k]["dailyReturn"]*risk[k-1]["stockWeight"] for k in range(i+1,j+1))
            results.append({"month":e[:6],"target":expected_target,"full60Vol":v,
                "actualMeanWeight":float(np.mean([r["stockWeight"] for r in risk[i+1:j+1]])),
                "fullReturn":period_stats(full,d,full[j]["date"])["return"],
                "dynamicReturn":exact["return"],"weightedFullDailySumDiagnostic":ideal,
                "pendingSellDays":sum(r["pendingSell"]>1e-8 for r in risk[i+1:j+1]),
                "dynamicFeesVsOpeningNAV":sum(r["fees"] for r in risk[i+1:j+1])/risk[i]["nav"]})
        print(json.dumps({"drawdownWindowAudit":{"months":results,"authorWindowStart":"20161125",
            "authorWindowEnd":"20181018","full":period_stats(full,"20161125","20181018"),
            "dynamic":period_stats(risk,"20161125","20181018"),"authorDynamicReturn":-.273,
            "independentTargetsChecked":len(results)}}),flush=True)
    # Exact comparison with the author guide, table 1-1 and table 5-2.
    cutoff="20261127"
    if full[-1]["date"]>=cutoff:
        cf=[r for r in full if r["date"]<=cutoff]
        cr=[r for r in risk if r["date"]<=cutoff]
        if cf[-1]["date"]!=cutoff or cr[-1]["date"]!=cutoff:
            raise ValueError("author comparison end date not available")
        crisis={}
        for name,b,e in [("2015_crash","20150612","20150915"),("2016_circuit","20151231","20160128"),("2024_microcap","20231229","20240207"),("2025_tariff","20250402","20250408")]:
            crisis[name]={"full":period_stats(cf,b,e),"dynamic":period_stats(cr,b,e)}
        print(json.dumps({"authorExactWindow":{"start":"20140102","end":cutoff,"full":audit(cf),"dynamic":audit(cr),"crisis":crisis,"formal":False}}),flush=True)
    print(json.dumps({"continuousAccountCheck":{"full":audit(full),"dynamic":audit(risk),"formal":False}}),flush=True)
    print(json.dumps({"fullV2ContinuousResearch":{"formal":False,"months":len(plans),
          "firstExecution":plans[0].execution,"lastSession":sessions[-1].date,
          "preheatMonths":12,"full":yearly(full),"dynamic":yearly(risk),
          "2024JanuaryTarget":next((x["officialTarget"] for x in monthly if x["execution"].startswith("202401")),None),
          "remainingGates":["historical source identity and industry vintage","dividend no-event coverage and financial version provenance","window-edge last valid cap/quote completeness"]}}),flush=True)

if __name__=="__main__":
    mode=sys.argv[1]
    if mode=="inputs":
        year=int(sys.argv[2])
        for kind,parts in required(year).items():
            for p in parts:print(kind,p)
    elif mode=="prepare":
        prepare(Path(sys.argv[2]),int(sys.argv[3]),Path(sys.argv[4]))
    elif mode=="replay":
        replay(Path(sys.argv[2]),Path(sys.argv[3]))
    else:raise ValueError("unknown mode")
