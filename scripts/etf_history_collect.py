"""Bounded, resumable private ETF history acquisition. Never logs price rows.
A-share calendar starts at guide's 20180801; US starts at 20060101.
A symbol is not marked covered unless its calendar and adjustment joins pass.
This is an acquisition stage, not the final published dashboard dataset.
"""
import datetime as dt,json,os,sqlite3,time
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
import tushare as ts
root=Path(os.environ["RUNNER_TEMP"])
db=sqlite3.connect(root/"etf-history.sqlite")
db.executescript("""
CREATE TABLE IF NOT EXISTS daily(m TEXT,t TEXT,d TEXT,close REAL,amount REAL,factor REAL,PRIMARY KEY(m,t,d));
CREATE TABLE IF NOT EXISTS catalog(m TEXT,t TEXT,info TEXT,PRIMARY KEY(m,t));
CREATE TABLE IF NOT EXISTS calendar(m TEXT,d TEXT,PRIMARY KEY(m,d));
CREATE TABLE IF NOT EXISTS coverage(m TEXT,t TEXT,first TEXT,last TEXT,rows INTEGER,state TEXT,PRIMARY KEY(m,t));
""")
report={"state":"partial","markets":{},"checkedAt":dt.datetime.now(dt.timezone.utc).isoformat(),"rawDataPublished":False,"dashboardReady":False}
def safe(e):
    s=str(e).lower()
    return "permission" if any(k in s for k in ["权限","积分","permission"]) else "rate_limit" if "频次" in s or "rate limit" in s else "missing_or_invalid_data"
def query(endpoint,fields,**kw):
    time.sleep(1.2)
    f=api.query(endpoint,fields=fields,**kw)
    if f is None or not set(fields.split(",")).issubset(f.columns):raise ValueError("schema")
    return f
def download(m,code,listed,start,end,calendar):
    if m=="A":
        p=query("fund_daily","ts_code,trade_date,close,amount",ts_code=code,start_date=start,end_date=end)
        a=query("fund_adj","ts_code,trade_date,adj_factor",ts_code=code,start_date=start,end_date=end)
    else:
        p=query("us_etf_daily","ts_code,trade_date,close,amount",ts_code=code,start_date=start,end_date=end)
        a=query("us_daily_adj","ts_code,trade_date,close,adj_factor",ts_code=code,start_date=start,end_date=end)
    if p.empty or a.empty or len(p)>= (5000 if m=="A" else 6000):raise ValueError("empty or possible truncation")
    for f in [p,a]:
        f["trade_date"]=f.trade_date.astype(str)
        if f.duplicated(["ts_code","trade_date"]).any() or not (f.ts_code==code).all():raise ValueError("identity")
    j=p.merge(a,on=["ts_code","trade_date"],how="left",suffixes=("","_factor"))
    if m=="US" and ((j.close-j.close_factor).abs()>0.0001).any():raise ValueError("close mismatch")
    for c in ["close","adj_factor","amount"]:j[c]=pd.to_numeric(j[c],errors="coerce")
    if not ((j.close>0)&(j.adj_factor>0)&(j.amount>=0)).all():raise ValueError("invalid factor, price or amount")
    # Tushare A-fund amount is thousand CNY; US amount is USD.
    if m=="A":j["amount"]*=1000
    j=j.sort_values("trade_date")
    dates=set(j.trade_date)
    expected={d for d in calendar if max(start,listed)<=d<=end}
    if not dates.issubset(set(calendar)):raise ValueError("out-of-calendar")
    # Preserve observed history; explicitly flag missing exchange sessions,
    # including suspensions, rather than fabricating data.
    state="complete" if dates==expected else "gaps"
    with db:
        db.execute("DELETE FROM daily WHERE m=? AND t=?",(m,code))
        db.executemany("INSERT INTO daily VALUES(?,?,?,?,?,?)",[(m,code,str(r.trade_date),float(r.close),float(r.amount),float(r.adj_factor)) for r in j.itertuples()])
        db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?,?)",(m,code,min(dates),max(dates),len(dates),state))
def market(m,start,endpoint,fields,cal_endpoint,zone,required,limit):
    # Use yesterday in each exchange timezone, never an unfinished session.
    cutoff=(dt.datetime.now(ZoneInfo(zone)).date()-dt.timedelta(days=1)).strftime("%Y%m%d")
    info=query(endpoint,fields,list_status="L")
    if info.empty or len(info)>=(5000 if m=="A" else 6000):raise ValueError("catalog empty or truncated")
    if info.ts_code.duplicated().any():raise ValueError("duplicate catalog")
    cal=query(cal_endpoint,"cal_date,is_open",start_date=start,end_date=cutoff,is_open="1",**({"exchange":"SSE"} if m=="A" else {}))
    days=sorted(set(cal.cal_date.astype(str)))
    if not days:raise ValueError("no calendar")
    end=days[-1]
    info=info[info.exchange.isin(["SH","SZ"] if m=="A" else ["NASDAQ","NYSE","NYSEARCA","BZX","NYSEAMERICAN","NYSE AMERICAN"])]
    info=info[info.list_date.astype(str)<=end]
    codes=set(info.ts_code.astype(str))
    if not set(required).issubset(codes):raise ValueError("missing benchmark")
    with db:
        db.execute("DELETE FROM catalog WHERE m=?",(m,))
        db.executemany("INSERT INTO catalog VALUES(?,?,?)",[(m,str(r["ts_code"]),json.dumps(r,ensure_ascii=False,default=str)) for r in info.fillna("").to_dict("records")])
        db.execute("DELETE FROM calendar WHERE m=?",(m,))
        db.executemany("INSERT INTO calendar VALUES(?,?)",[(m,d) for d in days])
    # Fetch required benchmarks first; always retry genuinely failed codes.
    cov={t:(last,state) for t,last,state in db.execute("SELECT t,last,state FROM coverage WHERE m=?",(m,))}
    old=[c for c in codes if c not in cov]
    stale=[c for c in codes if c in cov and cov[c][0]!=end]
    queue=list(dict.fromkeys([c for c in required if c in old or c in stale]+sorted(old)+sorted(stale)))
    listed=dict(zip(info.ts_code.astype(str),info.list_date.astype(str)))
    errors={}
    for code in queue[:limit]:
        try:download(m,code,listed[code],start,end,days)
        except Exception as e:
            cat=safe(e);errors[cat]=errors.get(cat,0)+1
            if cat=="permission" or cat=="rate_limit":break
    rows=list(db.execute("SELECT t,first,last,rows,state FROM coverage WHERE m=?",(m,)))
    rows=[r for r in rows if r[0] in codes]
    return {"expectedProducts":len(codes),"collectedProducts":len(rows),"latestExpectedSession":end,
      "productsThroughLatest":sum(r[2]==end for r in rows),"completeCalendarProducts":sum(r[2]==end and r[4]=="complete" for r in rows),
      "priceRows":sum(r[3] for r in rows),"calendarSessions":len(days),"errors":errors,
      "benchmarks":[{"code":c,"status":next(({"first":r[1],"last":r[2],"rows":r[3],"state":r[4]} for r in rows if r[0]==c),None)} for c in required]}
try:
    token=os.getenv("TUSHARE_TOKEN","").strip()
    if not token:raise RuntimeError("missing_secret")
    api=ts.pro_api(token)
    for m,start,ep,fields,cal,zone,req in [
      ("A","20180801","etf_basic","ts_code,csname,extname,cname,index_code,index_name,list_date,list_status,exchange","trade_cal","Asia/Shanghai",["512890.SH","510300.SH","510210.SH","159915.SZ"]),
      ("US","20060101","us_etf_basic","ts_code,enname,list_date,list_status,exchange","us_tradecal","America/New_York",["SPY","BIL","AGG"])]:
        try:
            report["markets"][m]=market(m,start,ep,fields,cal,zone,req,20)
        except Exception as e:report["markets"][m]={"error":safe(e)}
    report["state"]="acquisition_partial"
finally:
    db.commit();db.close()
    (root/"etf-history-status.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
