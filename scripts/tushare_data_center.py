"""Personal Tushare research data, local storage only by default.

Run:
  pip install tushare six pandas numpy cryptography
  set TUSHARE_TOKEN in your private environment
  python scripts/tushare_data_center.py --start 20170101 --out private-data.json
Use --start 20260101 for a shorter pilot. Local SQLite cache avoids re-fetching
completed dates. Never commit cache or output to a public repository.
"""
import argparse, collections, datetime as dt, json, math, os, re, sqlite3, time, threading
from pathlib import Path
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
import tushare as ts

MARKETS={"all_a":"全A（沪深）","chinext":"创业板整体","star":"科创板整体"}
def board(k):
    if re.fullmatch(r"(300|301|302)\d{3}\.SZ",k):return "chinext"
    if re.fullmatch(r"(688|689)\d{3}\.SH",k):return "star"
    if re.fullmatch(r"(600|601|603|605)\d{3}\.SH|(000|001|002|003)\d{3}\.SZ",k):return "main"
def finite(v):
    return v is not None and math.isfinite(float(v))
def rank_exp(values):
    import bisect
    a=[];out=[]
    for v in values:
        l=bisect.bisect_left(a,v);h=bisect.bisect_right(a,v)
        a.insert(h,v);out.append(100*(l+h+2)/2/len(a))
    return out
_query_lock=threading.Lock()
_next_request=0.0
def pace_tushare_request():
    # Shared across thread workers. 5000-point accounts have a published
    # general request-frequency tier; avoid bursting all four endpoints.
    # Shared token budget: 0.50s reservation gap = at most 120 calls/min per process.
    global _next_request
    with _query_lock:
        now=time.monotonic()
        scheduled=max(now,_next_request)
        _next_request=scheduled+0.50
        delay=scheduled-now
    if delay>0:time.sleep(delay)

def query(token,endpoint,**kwargs):
    # Preserve the useful error category and endpoint, but never print tokens.
    # Previous code discarded the original exception and made 25-second failures
    # impossible to troubleshoot without repeatedly restarting the entire job.
    for attempt in range(3):
        try:
            pace_tushare_request()
            result=ts.pro_api(token).query(endpoint,**kwargs)
            if result is None or not hasattr(result,"columns"):
                raise RuntimeError("API returned a missing/non-tabular payload")
            return result
        except Exception as exc:
            if attempt==2:
                cause=str(exc).replace(token,"[REDACTED]")
                cause=re.sub(r"(?i)(token|authorization|password)\s*[:=]\s*[^,\s}]+",
                             r"\1=[REDACTED]",cause)
                safe_args={k:v for k,v in kwargs.items() if k in
                           ("trade_date","start_date","end_date","list_status")}
                raise RuntimeError(
                    "Tushare endpoint "+endpoint+" failed after three attempts; "+
                    "params="+str(safe_args)+"; error="+type(exc).__name__+
                    ": "+cause[:350]) from None
            # Respect provider rate limits; never hammer the endpoint on 429.
            msg=str(exc).lower()
            time.sleep(60 if any(x in msg for x in ('429','rate limit','too many requests','频次','频率','每分钟')) else 2**attempt)
def datefmt(s):return str(s)[:4]+"-"+str(s)[4:6]+"-"+str(s)[6:8]
def require(d,cols,minimum,cap=6000,endpoint="unknown",day=""):
    missing=set(cols)-set(d.columns)
    if len(d)<minimum or len(d)>=cap or missing:
        raise RuntimeError(
            "Tushare response validation failed: endpoint="+endpoint+
            ", date="+str(day)+", rows="+str(len(d))+
            ", expected_min="+str(minimum)+", max_exclusive="+str(cap)+
            ", missing_columns="+str(sorted(missing)))
    if "ts_code" in d and d.ts_code.duplicated().any():
        raise RuntimeError("Duplicate stock code from "+endpoint+" on "+str(day))
    return d
def main(args):
    token=os.environ.get("TUSHARE_TOKEN","").strip()
    if not token:raise RuntimeError("TUSHARE_TOKEN not configured")
    today=dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    end=args.end or (today.date() if today.hour>=18 else today.date()-dt.timedelta(days=1)).strftime("%Y%m%d")
    cal=query(token,"trade_cal",exchange="SSE",start_date=args.start,end_date=end,is_open="1")
    dates=sorted(set(cal.cal_date.astype(str)))
    if len(dates)<140:raise RuntimeError("At least 140 sessions needed for warmup")
    con=sqlite3.connect(args.cache)
    con.execute("create table if not exists daily (d text primary key, rows text not null)")
    meta=[]
    for s in ("L","D","P"):
        d=query(token,"stock_basic",list_status=s,fields="ts_code,name,list_date,delist_date,industry")
        meta+=d.to_dict("records")
    master={x["ts_code"]:x for x in meta if board(x["ts_code"])}
    warnings=["前三个全市场口径；创业板指与科创50成分暂未计算，需精确调仓历史或依PDF模拟。行业时点分类未通过完整历史验收，行业乖离留空。"]
    windows={};counts=collections.Counter();prev={};sent={k:[] for k in MARKETS};prices={k:[] for k in MARKETS}
    ref={k:1000. for k in MARKETS}
    skipped=0; latest_rows=[]; last_day=None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i,d in enumerate(dates):
            cached=con.execute("select rows from daily where d=?",(d,)).fetchone()
            if cached and i<len(dates)-2:
                records=json.loads(cached[0])
            else:
                requests=[
                  ("daily",dict(trade_date=d,fields="ts_code,trade_date,close,pre_close,amount")),
                  ("daily_basic",dict(trade_date=d,fields="ts_code,total_mv,pe_ttm,pb,dv_ttm")),
                  ("adj_factor",dict(trade_date=d,fields="ts_code,adj_factor")),
                  ("stock_st",dict(trade_date=d,fields="ts_code,trade_date"))]
                fs=[pool.submit(query,token,ep,**kw) for ep,kw in requests]
                bars,basic,fac,st=[f.result() for f in fs]
                require(bars,["ts_code","trade_date","close","pre_close","amount"],1000,endpoint="daily",day=d)
                require(basic,["ts_code","total_mv","pe_ttm","pb","dv_ttm"],1000,endpoint="daily_basic",day=d)
                require(fac,["ts_code","adj_factor"],1000,endpoint="adj_factor",day=d)
                require(st,["ts_code","trade_date"],0,1000,endpoint="stock_st",day=d)
                for b in (bars,st):
                    if len(b) and set(b.trade_date.astype(str))!={d}:raise RuntimeError("Unexpected trade date")
                bars=bars[bars.ts_code.map(board).notna()]
                a=bars.merge(basic,on="ts_code",how="left",validate="one_to_one").merge(fac,on="ts_code",how="left",validate="one_to_one")
                a["is_st"]=a.ts_code.isin(set(st.ts_code))
                a["adj_factor"]=pd.to_numeric(a.adj_factor,errors="coerce")
                valid_factor=a.adj_factor.notna() & np.isfinite(a.adj_factor) & (a.adj_factor>0)
                if valid_factor.mean()<.90:raise RuntimeError("Adjusted factor coverage below 90% on "+d)
                if (~valid_factor).any():
                    print("EXCLUDED invalid adjustment factors",d,int((~valid_factor).sum()),
                          "of",len(a),flush=True)
                a=a.loc[valid_factor].copy()
                if a.total_mv.isna().mean()>.02:raise RuntimeError("Market cap coverage below 98% "+d)
                a["adj_close"]=a.close*a.adj_factor
                a["mcap"]=a.total_mv*10000
                if not np.isfinite(a.adj_close).all() or (a.adj_close<=0).any():raise RuntimeError("Invalid adjusted prices")
                records=json.loads(a.to_json(orient="records",double_precision=12))
                con.execute("insert or replace into daily values (?,?)",(d,json.dumps(records,separators=(",",":"),allow_nan=False)))
                con.commit()
            current={r["ts_code"]:r for r in records}
            if len(current)!=len(records) or len(current)<1000:raise RuntimeError("Invalid daily universe "+d)
            if prev and len(current)<.90*len(prev):raise RuntimeError("Universe falls >10% "+d)
            ag={k:[0,0,0,0,0.] for k in MARKETS};weighted={k:[0.,0.,0] for k in MARKETS}
            for code,r in current.items():
                old=prev.get(code)
                if not old or r["is_st"] or not finite(r.get("mcap")) or r["mcap"]<=0:
                    skipped+=1;continue
                ret=r["adj_close"]/old["adj_close"]-1
                if not finite(ret):continue
                # Tushare pre_close is ex-rights reference, not used as an adjusted previous price.
                if finite(r.get("pre_close")) and r["pre_close"]>0:
                    check=r["close"]/r["pre_close"]-1
                    if abs(ret-check)>.01:raise RuntimeError("Adjustment cross-check differs by >1 percentage point "+d+" "+code)
                counts[code]+=1;win=windows.setdefault(code,collections.deque(maxlen=20));win.append((r["adj_close"],ret))
                b=board(code);keys=["all_a"]+([b] if b in ("chinext","star") else [])
                mature=len(win)==20
                for k in keys:
                    a=ag[k];a[0]+=1
                    if mature:
                        p=[x[0] for x in win];a[1]+=1;a[2]+=int(p[-1]>=max(p))-int(p[-1]<=min(p));a[3]+=int(p[-1]>sum(p)/20);a[4]+=sum(x[1]>0 for x in win)/20
                    if counts[code]>=120:
                        w=1. if k=="all_a" else old.get("mcap")
                        if finite(w) and w>0:
                            a=weighted[k];a[0]+=ret*w;a[1]+=w;a[2]+=1
            for k,a in ag.items():
                if a[1] and d>="20220101":sent[k].append(dict(date=datefmt(d),n=a[0],valid20=a[1],x1=a[2],x2=a[3],x3=round(a[4]/a[1],12)))
            for k,a in weighted.items():
                if a[1]>0:
                    ref[k]*=1+a[0]/a[1];prices[k].append((d,ref[k],a[2]))
                elif prices[k]:raise RuntimeError("Market reference gap "+k+" "+d)
            prev=current;latest_rows=records;last_day=d
            if i%20==0:print("Processed",i+1,"of",len(dates),"sessions; rows",len(current),flush=True)
    bias={}
    for k,series in sent.items():
        if not series or series[-1]["date"]!=datefmt(last_day):continue
        ranks=[rank_exp([r[f] for r in series]) for f in ("x1","x2","x3")]
        for i,r in enumerate(series):r["score"]=sum(a[i] for a in ranks)/3
    for k,series in prices.items():
        ema=None;rows=[]
        for i,(d,p,n) in enumerate(series):
            ema=p if ema is None else (2*p+19*ema)/21
            if i>=19 and d>="20180101":
                ma200=np.mean([x[1] for x in series[i-199:i+1]]) if i>=199 else None
                high=max(x[1] for x in series[i-249:i+1]) if i>=249 else None
                rows.append(dict(date=datefmt(d),n=n,bias=100*math.log(p/ema),ma200=(100*(p/ma200-1) if ma200 else None),drawdown=(100*(p/high-1) if high else None)))
        for r,p in zip(rows,rank_exp([r["bias"] for r in rows])):r["percentile"]=p
        if rows:bias[k]=dict(name=MARKETS[k],type="market",rows=rows)
    # Confirm that every requested SSE trading session was actually committed to
    # SQLite; having the earliest day alone is NOT proof of complete history.
    stored_dates=[d for (d,) in con.execute(
        "select d from daily where d>=? and d<=? order by d", (args.start,last_day))]
    if stored_dates != dates:
        missing=sorted(set(dates)-set(stored_dates))
        raise RuntimeError("History database has missing sessions: "+
                           str(len(missing))+" (first "+str(missing[:3])+")")
    print("VERIFIED requested history",len(stored_dates),"sessions from",
          stored_dates[0],"to",stored_dates[-1],flush=True)
    # Current daily valuations and historical percentiles for every active covered stock.
    # Use actual dates; never label a short pilot as complete 3/5/10-year history.
    from array import array
    current_rows={r["ts_code"]:r for r in latest_rows}
    histories={k:[array("I"),array("d"),array("d"),array("d")] for k in current_rows}
    for day,raw in con.execute("select d, rows from daily where d>=? and d<=? order by d",(args.start,last_day)):
        for r in json.loads(raw):
            h=histories.get(r["ts_code"])
            if h is None:continue
            h[0].append(int(day))
            for a,key in zip(h[1:],("pe_ttm","pb","dv_ttm")):
                v=r.get(key)
                a.append(float(v) if finite(v) and (v>=0 if key=="dv_ttm" else v>0) else float("nan"))
    current_valuation={}
    end_date=pd.Timestamp(datefmt(last_day))
    for code,r in current_rows.items():
        info=master.get(code,{})
        h=histories[code];days=np.asarray(h[0]);vals=[np.asarray(x) for x in h[1:]]
        periods={}
        for years in (3,5,10):
            cutoff=int((end_date-pd.DateOffset(years=years)).strftime("%Y%m%d"))
            selected=days>=cutoff
            actual=days[selected]
            metrics={}
            for key,series in zip(("pe","pb","yieldPct"),vals):
                a=series[selected];a=a[np.isfinite(a)]
                c=r.get({"pe":"pe_ttm","pb":"pb","yieldPct":"dv_ttm"}[key])
                n=len(a)
                if n<60 or not finite(c) or (c<0 if key=="yieldPct" else c<=0):
                    metrics[key]=dict(n=n,rank=None,quantiles=None)
                else:
                    rank=100*(int(np.count_nonzero(a<c))+(int(np.count_nonzero(a==c))+1)/2)/n
                    metrics[key]=dict(n=n,rank=round(rank,2),quantiles=[round(float(x),4) for x in np.quantile(a,[.10,.25,.50,.75,.90])])
            list_date=info.get("list_date")
            listed=int(list_date) if isinstance(list_date,str) and re.fullmatch(r"[0-9]{8}",list_date) else None
            if listed is not None and listed>cutoff:
                coverage="since_listing"
            elif int(args.start)<=cutoff and len(actual) and (pd.Timestamp(datefmt(str(actual[0])))-pd.Timestamp(datefmt(str(cutoff)))).days<=10:
                coverage="complete_window"
            else:
                coverage="partial"
            periods[str(years)]=dict(start=datefmt(str(actual[0])) if len(actual) else None,end=datefmt(last_day),coverage=coverage,metrics=metrics)
        industry=info.get("industry") or "未知"
        current_valuation[code]=dict(name=info.get("name",code),industry=industry,primary="pb" if "银行" in industry else "pe",date=datefmt(last_day),price=r.get("close"),pe=r.get("pe_ttm"),pb=r.get("pb"),yieldPct=r.get("dv_ttm"),periods=periods)
    # Exact individual daily valuation series, fetched for selected tickers only.
    valuation={}
    selected=[x.strip().upper() for x in args.codes.split(",") if x.strip()]
    for code in selected:
        if code not in master:raise RuntimeError("Unknown stock "+code)
        d=query(token,"daily_basic",ts_code=code,start_date="20170101",end_date=last_day,fields="ts_code,trade_date,pe_ttm,pb,dv_ttm,total_mv,close")
        if len(d)>=6000 or d.trade_date.duplicated().any():raise RuntimeError("Individual valuation rows incomplete")
        d=d.sort_values("trade_date")
        rr=json.loads(d.to_json(orient="records"))
        info=master[code];industry=info.get("industry") or "未知"
        valuation[code]=dict(name=info.get("name",code),industry=industry,primary="pb" if "银行" in industry else "pe_ttm",rows=[dict(date=datefmt(r["trade_date"]),pe=r.get("pe_ttm"),pb=r.get("pb"),yieldPct=r.get("dv_ttm"),cap=r.get("total_mv"),close=r.get("close")) for r in rr])
    if args.start>"20170131":warnings.append("试运行历史起点较晚；情绪和乖离分位仅比较实际可用历史，不可与完整版直接比较。")
    warnings.append("无行情的股票日期不跨日计算收益；停牌日价格和历史成分/行业缺失尚未补全。")
    payload=dict(generatedAt=dt.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),source="Tushare Pro（个人研究）",basis="post_adjusted",mode="expanding",asOf=datefmt(last_day),historyStart=datefmt(dates[0]),synthetic=False,sentiment=sent,bias=bias,warnings=warnings,valuation=valuation,current_valuation=current_valuation,audit=dict(sessions=len(dates),cached_sessions=len(stored_dates),history_complete_since_2017=(args.start<="20170101" and stored_dates==dates),latest_rows=len(latest_rows),excluded_observations=skipped))
    if args.check_only:
        print("VALIDATED current valuation stocks",len(current_valuation));print("VALIDATED session count",len(dates),"latest universe",len(latest_rows),"sentiment lengths",{k:len(v) for k,v in sent.items()},"bias lengths",{k:len(v["rows"]) for k,v in bias.items()},"valuation samples",{k:len(v["rows"]) for k,v in valuation.items()})
    else:
        out=Path(args.out);out.parent.mkdir(parents=True,exist_ok=True)
        tmp=out.with_suffix(".tmp");tmp.write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False,separators=(",",":")),encoding="utf-8");tmp.replace(out)
        print("Private file written; import only on your own device.")
    con.close()
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--start",default="20170101");p.add_argument("--end");p.add_argument("--cache",default="private-tushare-cache.sqlite");p.add_argument("--out",default="private-tushare-data.json");p.add_argument("--codes",default="600036.SH,600519.SH");p.add_argument("--check-only",action="store_true");main(p.parse_args())
