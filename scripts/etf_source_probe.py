"""Probe ETF-specific permissions and actual historical coverage. No raw data in logs."""
import os,json,datetime as dt, time
from pathlib import Path
import tushare as ts
from zoneinfo import ZoneInfo
import pandas as pd
out=Path("etf-source-status.json")
now=dt.datetime.now(dt.timezone.utc)
report={"checkedAt":now.isoformat(),"state":"incomplete","checks":{},"historicalDatabaseBuilt":False,"rawDataPublished":False}
token=os.getenv("TUSHARE_TOKEN","").strip()
api=ts.pro_api(token) if token else None
def query(label,endpoint,fields,**kw):
    try:
        if api is None: raise RuntimeError("missing_secret")
        time.sleep(1.1)
        f=api.query(endpoint,fields=fields,**kw)
        needed=set(fields.split(","))
        if f is None or f.empty or not needed.issubset(f.columns): raise ValueError("empty_or_schema")
        d={"state":"pass","rows":len(f)}
        if "trade_date" in f:
            dates=f.trade_date.astype(str)
            d.update(firstDate=dates.min(),lastDate=dates.max(),distinctDates=int(dates.nunique()))
        if "adj_factor" in f:
            a=pd.to_numeric(f.adj_factor,errors="coerce")
            d["positiveFactors"]=int((a>0).sum())
            if not (a>0).all(): d["state"]="invalid_factor"
        report["checks"][label]=d
        print(label,d)
        return f
    except Exception as e:
        m=str(e).lower()
        category=("permission" if any(x in m for x in ["权限","积分","permission"]) else "missing_secret" if "missing_secret" in m else "empty_or_schema" if "empty_or_schema" in m else "rate_limit" if "频次" in m or "rate limit" in m else "network_or_provider")
        report["checks"][label]={"state":"fail","category":category}
        print(label,category)
        return None
def hist(market,code,endpoint,factor,start,end):
    fields="ts_code,trade_date,close,amount"
    p=query(market+"_"+code+"_price",endpoint,fields,ts_code=code,start_date=start,end_date=end)
    a=query(market+"_"+code+"_factor",factor,"ts_code,trade_date,adj_factor",ts_code=code,start_date=start,end_date=end)
    if p is not None and a is not None:
        j=p.merge(a,on=["ts_code","trade_date"],how="inner")
        report["checks"][market+"_"+code+"_join"]={"state":"pass" if len(j)==len(p) and len(j)>0 and not j.duplicated(["ts_code","trade_date"]).any() else "incomplete","priceRows":len(p),"matchedRows":len(j)}
try:
    end=(now.astimezone(ZoneInfo("Asia/Shanghai")).date()-dt.timedelta(days=1)).strftime("%Y%m%d")
    query("A_catalog","etf_basic","ts_code,csname,extname,cname,index_code,index_name,list_date,list_status,exchange",list_status="L")
    query("A_calendar","trade_cal","cal_date,is_open",exchange="SSE",start_date="20180801",end_date=end,is_open="1")
    for code in ["512890.SH","510300.SH","510210.SH","159915.SZ"]:
        hist("A",code,"fund_daily","fund_adj","20180801",end)
    query("US_catalog","us_etf_basic","ts_code,enname,list_date,list_status,exchange",list_status="L")
    query("US_calendar","us_tradecal","cal_date,is_open",start_date="20160101",end_date=end,is_open="1")
    for code in ["SPY","BIL","AGG"]:
        # Stock/ETF endpoints were separated in Nov 2026. Probe adjusted
        # endpoint explicitly; a raw ETF close is NOT an adjusted history.
        p=query("US_"+code+"_price","us_etf_daily","ts_code,trade_date,close,amount",ts_code=code,start_date="20160101",end_date=end)
        a=query("US_"+code+"_adjusted","us_daily_adj","ts_code,trade_date,close,adj_factor",ts_code=code,start_date="20160101",end_date=end)
        if p is not None and a is not None:
            j=p.merge(a,on=["ts_code","trade_date"],suffixes=("_raw","_adj"))
            report["checks"]["US_"+code+"_join"]={"state":"pass" if len(j)==len(p) and len(j)>0 and not j.duplicated(["ts_code","trade_date"]).any() and (j.close_raw-j.close_adj).abs().max()<0.0001 and (j.adj_factor>0).all() else "incomplete","priceRows":len(p),"matchedRows":len(j)}
    report["state"]="sample_pass" if report["checks"] and all(v["state"]=="pass" for v in report["checks"].values()) else "sample_failed"
finally:
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
raise SystemExit(0 if report["state"]=="sample_pass" else 1)
