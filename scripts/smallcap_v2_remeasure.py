"""Re-measure the OBSERVATION lists with V2 execution; not a V2 selection."""
import os,sys,json,datetime,math
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from smallcap_observer import run,number
from smallcap_v2_account import Mark,Session,Signal,replay_both,direction
from tushare_data_center import query
import pandas as pd

token=os.environ["TUSHARE_TOKEN"]
months=run(sys.argv[1],capture_all=True)
signals=[Signal(m["signal"].replace("-",""),m["execution"].replace("-",""),tuple(s["code"] for s in m["stocks"])) for m in months if m["execution"]]
if len(signals)<4: raise RuntimeError("Need enough consecutive observation lists")
first=signals[0].date
end=signals[-1].execution
codes=set(c for s in signals for c in s.stocks)
start=(pd.Timestamp(first)-pd.Timedelta(days=35)).strftime("%Y%m%d")
cal=query(token,"trade_cal",exchange="SSE",start_date=start,end_date=end,is_open="1")
days=sorted(set(cal.cal_date.astype(str)))
if first not in days or end not in days: raise RuntimeError("Calendar gap")
profiles={}
for status in ("L","D","P"):
    f=query(token,"stock_basic",list_status=status,fields="ts_code,list_date,delist_date")
    profiles.update({r["ts_code"]:r for r in f.to_dict("records")})
if codes-set(profiles): raise RuntimeError("Missing listing identity")
delist={}
for c in codes:
    d=str(profiles[c].get("delist_date") or "")
    if len(d)==8 and d.isdigit() and first<=d<=end:
        delist[c]=next(t for t in days if t>=d)
last={}
sessions=[]
counts=dict(quoted=0,unquoted=0,halted=0,limitFallback=0,missingPrior=0)
def num(v):
    x=number(v)
    return float(x) if math.isfinite(x) else None
def day_query(ep,fields,day):
    f=query(token,ep,trade_date=day,fields=fields)
    if not set(fields.split(","))<=set(f.columns):
        raise ValueError("Missing columns "+ep)
    if ep!="suspend_d" and (len(f)<1000 or len(f)>=6000):
        raise ValueError("Suspect cross-section "+ep+" "+day)
    if len(f) and set(f.trade_date.astype(str))!={day}: raise ValueError("Unexpected date "+ep)
    return f[f.ts_code.isin(codes)]
def mapping(f):
    if f.ts_code.duplicated().any(): raise ValueError("Duplicate raw security quote")
    return f.set_index("ts_code").to_dict("index")
def close_halted(g):
    if g is None or g.empty:return False
    r=g[g.suspend_type.astype(str)=="R"]
    for _,row in g[g.suspend_type.astype(str)=="S"].iterrows():
        t=str(row.suspend_timing or "")
        if t in ("","None","nan","NaN"):
            if r.empty:return True
        elif "15:00" in t or "1500" in t:return True
        # Unknown partial-session formats are conservatively blocked.
        elif "-" not in t:return True
    return False
with ThreadPoolExecutor(max_workers=4) as ex:
    for day in days:
        jobs=[("daily","ts_code,trade_date,close,pre_close,vol"),("adj_factor","ts_code,trade_date,adj_factor")]
        if day>=first:jobs += [("stk_limit","ts_code,trade_date,up_limit,down_limit"),("suspend_d","ts_code,trade_date,suspend_timing,suspend_type")]
        frames=[f.result() for f in [ex.submit(day_query,e,fields,day) for e,fields in jobs]]
        bars,fac=map(mapping,frames[:2])
        lim={}
        susp={}
        if len(frames)>2:
            for c,g in frames[2].groupby("ts_code"):
                ups=[v for x in g.up_limit if (v:=num(x)) is not None and v>0]
                dns=[v for x in g.down_limit if (v:=num(x)) is not None and v>0]
                lim[c]=(min(ups) if ups else None,max(dns) if dns else None)
            susp={c:g for c,g in frames[3].groupby("ts_code")}
        marks={}
        for c in sorted(codes):
            b=bars.get(c,{})
            p,v,adj=num(b.get("close")),num(b.get("vol")),num(fac.get(c,{}).get("adj_factor"))
            ld=str(profiles[c].get("list_date") or "")
            dd=str(profiles[c].get("delist_date") or "")
            listed=ld<=day and not(len(dd)==8 and dd.isdigit() and dd<=day)
            quoted=listed and p is not None and p>0 and v is not None and v>0
            if quoted and (adj is None or adj<=0):raise ValueError("Invalid adjustment on valid quote")
            prior=c in last
            gross=1.
            if quoted:
                price=p*adj
                if prior:gross=price/last[c]
                last[c]=price
            if day<first:continue
            halted=close_halted(susp.get(c))
            upper,lower=lim.get(c,(None,None))
            buy,sell=direction(p or 0.,num(b.get("pre_close")),upper,lower,None,quoted,halted,prior,day)
            marks[c]=Mark(gross,buy,sell)
            counts["quoted" if quoted else "unquoted"]+=1
            counts["halted"]+=int(halted)
            counts["limitFallback"]+=int(quoted and (upper is None or lower is None))
            counts["missingPrior"]+=int(quoted and not prior)
        if day>=first:
            sessions.append(Session(day,marks,frozenset(c for c,d in delist.items() if d==day)))
        print("Replay source day",day,flush=True)
monthly,full,risk=replay_both(sessions,signals)
last_month=monthly[-1]
comparison=[dict(signal=m["signal"],execution=m["execution"],observationTarget=old["observationTarget"],
                 remeasuredObservationTarget=m["officialTarget"],annualizedVolatility=m["annualizedVolatility"],windowDays=m["windowDays"])
            for m,old in zip(monthly,months)]
result=dict(generatedAt=datetime.datetime.now(datetime.timezone.utc).isoformat(),mode="observation_lists_v2_execution_diagnostic",
            fullV2Verified=False,officialTarget=None,firstSignal=first,lastSignal=last_month["signal"],
            latest=comparison[-1],months=comparison,sessionCount=len(sessions),coverage=counts,
            caveats=["Uses regenerated observation lists, not formal V2 factor-selected lists.",
                     "Starts at recent observation history, not the required continuous 2014 account.",
                     "No verified historical code-change mapping; unknown suspend timing conservatively blocked; no separate status feed.",
                     "This diagnostic does not replace the published observation target or publish official V2 positions."])
Path("smallcap-v2-remeasurement-status.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
print("REMEASUREMENT",json.dumps(result["latest"],ensure_ascii=False),flush=True)
