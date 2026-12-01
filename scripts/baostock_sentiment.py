"""Free BaoStock pilot: three market breadth series, all-A equal-weight proxy.
No market cap or industry estimates; no current constituents backfill.
Usage: python scripts/baostock_sentiment.py --start 2026-01-01
"""
import argparse, collections, datetime as dt, json, math, re, time
from pathlib import Path
from zoneinfo import ZoneInfo
import baostock as bs
import pandas as pd

def rows(result):
    if result.error_code != "0":
        raise RuntimeError(str(result.error_code)+": "+str(result.error_msg))
    items=[]
    while result.next():
        items.append(dict(zip(result.fields,result.get_row_data())))
    if result.error_code!="0":
        raise RuntimeError(str(result.error_msg))
    return items

def board(code):
    if re.fullmatch(r"sz\.(300|301|302)\d{3}",code): return "chinext"
    if re.fullmatch(r"sh\.(688|689)\d{3}",code): return "star"
    if re.fullmatch(r"(sh\.(600|601|603|605)|sz\.(000|001|002|003))\d{3}",code): return "main"

def run(start,end,out):
    login=bs.login()
    if login.error_code!="0": raise RuntimeError(login.error_msg)
    try:
        calendar=[r["calendar_date"] for r in rows(bs.query_trade_dates(start_date=start,end_date=end)) if r["is_trading_day"]=="1"]
        if len(calendar)<140: raise RuntimeError("Need at least 140 trading sessions for pilot")
        if not hasattr(bs,"query_daily_history_k_AStock") or not hasattr(bs,"query_daily_adjust_factor"):
            raise RuntimeError("BaoStock SDK lacks batch APIs")
        ids=("all_a","chinext","star")
        series={k:[] for k in ids}; windows={}; counts=collections.Counter(); prev={}; factor={}; prices=[]; value=1000.; last_count=0; last_day=None; verified=0
        for i,d in enumerate(calendar):
            raw=rows(bs.query_daily_history_k_AStock(date=d))
            daily={r["code"]:r for r in raw if board(r["code"])}
            if len(daily)!=sum(bool(board(r["code"])) for r in raw): raise RuntimeError("Duplicate stock "+d)
            # Check the independent dated universe rather than today's stock list.
            expected={r["code"] for r in rows(bs.query_all_stock(day=d)) if board(r["code"])}
            if not expected or set(daily)!=expected or len(daily)<1000 or (last_count and len(daily)<.98*last_count):
                raise RuntimeError("Incomplete daily universe "+d+" bars="+str(len(daily))+" expected="+str(len(expected)))
            events={}
            for r in rows(bs.query_daily_adjust_factor(date=d)):
                if board(r["code"]):
                    if r["dividOperateDate"]!=d or r["code"] in events: raise RuntimeError("Invalid factor event "+d)
                    f=float(r["adjustFactor"])
                    if not math.isfinite(f) or f<=0: raise RuntimeError("Invalid factor")
                    events[r["code"]]=f
            agg={k:[0,0,0,0,0.] for k in ids}; returns=[]; current={}
            for code,r in daily.items():
                if r.get("adjustflag")!="3" or r.get("isST") not in ("0","1"): raise RuntimeError("Unexpected raw price or ST flag "+code+" "+d)
                close=float(r["close"])
                if not math.isfinite(close) or close<=0: raise RuntimeError("Invalid close "+code+" "+d)
                prev_row=prev.get(code)
                f=factor.get(code,1.)
                if code in events and prev_row:
                    f*=events[code]
                    # Validate event factor against previous raw price and ex-rights reference.
                    reference=float(r["preclose"])
                    if reference<=0 or abs(events[code]/(prev_row[0]/reference)-1)>.003:
                        raise RuntimeError("Factor definition mismatch "+code+" "+d)
                    verified+=1
                factor[code]=f; adj=close*f
                current[code]=(close,adj)
                if not prev_row or r["isST"]=="1": continue
                ret=adj/prev_row[1]-1
                # Independent check against exchange reference price, never use raw pct as model input.
                pre=float(r["preclose"])
                if pre<=0 or abs(ret-(close/pre-1))>.003:
                    raise RuntimeError("Return adjustment mismatch "+code+" "+d)
                counts[code]+=1
                win=windows.setdefault(code,collections.deque(maxlen=20))
                win.append((adj,ret))
                mature=len(win)==20
                keys=["all_a"]+([board(code)] if board(code)!="main" else [])
                for k in keys:
                    a=agg[k];a[0]+=1
                    if mature:
                        p=[x[0] for x in win];a[1]+=1;a[2]+=int(adj>=max(p))-int(adj<=min(p));a[3]+=int(adj>sum(p)/20);a[4]+=sum(x[1]>0 for x in win)/20
                if counts[code]>=120: returns.append(ret)
            for k,a in agg.items():
                if a[1]:
                    series[k].append(dict(date=d,n=a[0],valid20=a[1],x1=a[2],x2=a[3],x3=round(a[4]/a[1],12)))
            if returns:
                value*=1+sum(returns)/len(returns)
                prices.append(dict(date=d,p=value,n=len(returns)))
            elif prices: raise RuntimeError("All-A equal-weight series gap "+d)
            prev=current;last_count=len(daily);last_day=d
            if i%10==0: print(d,"stocks",last_count,"verified events",verified,flush=True)
            time.sleep(.15)
        if verified==0: raise RuntimeError("No adjustment events verified")
        # Pilot expanding ranks start at first mature observation in actual available interval.
        def exp_rank(values):
            import bisect
            seen=[];output=[]
            for v in values:
                l=bisect.bisect_left(seen,v);h=bisect.bisect_right(seen,v)
                seen.insert(h,v);output.append(100*(l+h+2)/2/len(seen))
            return output
        for k,a in series.items():
            if len(a)<60 or a[-1]["date"]!=last_day: raise RuntimeError("Insufficient sentiment history "+k)
            ranks=[exp_rank([r[x] for r in a]) for x in ("x1","x2","x3")]
            for i,r in enumerate(a): r["score"]=sum(x[i] for x in ranks)/3
        ema=None; bias=[]
        for i,r in enumerate(prices):
            ema=r["p"] if ema is None else (2*r["p"]+19*ema)/21
            if i>=19: bias.append(dict(date=r["date"],n=r["n"],bias=100*math.log(r["p"]/ema)))
        for r,q in zip(bias,exp_rank([r["bias"] for r in bias])):r["percentile"]=q
        if not bias or bias[-1]["date"]!=last_day: raise RuntimeError("Insufficient bias history")
        result=dict(source="BaoStock 免费试运行（全A等权、三市场情绪）",basis="post_adjusted",mode="expanding",asOf=last_day,historyStart=calendar[0],sentiment=series,bias={"all_a":dict(name="全A等权试运行",type="market",rows=bias)},synthetic=False,warnings=["试运行历史起点 "+calendar[0]+"，不是PDF完整2017/2022历史口径","三市场情绪按日行情计算；全A等权参考篮子未取得实际总市值，未执行总市值资格筛选","创业板指、科创50成分及行业/全板块市值加权乖离缺数据，留空","逐日行情与证券列表交叉核验；仍依赖供应商历史覆盖、复权及退市资料"],audit={"daily_universe_checked":len(calendar),"verified_adjustment_events":verified,"latest_stock_count":last_count})
        path=Path(out);path.parent.mkdir(parents=True,exist_ok=True)
        tmp=path.with_suffix(".tmp");tmp.write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),encoding="utf-8");tmp.replace(path)
        print("SUCCESS",last_day,"stocks",last_count,"events",verified,flush=True)
    finally: bs.logout()

if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--start",default="2026-01-01");parser.add_argument("--end",default=(dt.datetime.now(ZoneInfo("Asia/Shanghai")).date()-dt.timedelta(days=1)).isoformat());parser.add_argument("--out",default="market-sentiment-data.json");args=parser.parse_args();run(args.start,args.end,args.out)
