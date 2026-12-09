"""Read-only Alpaca ETF history preflight. Publish metadata only.
Never use order endpoints or print headers, response bodies or raw market rows.
"""
import os,json,datetime as dt,math,time
from pathlib import Path
from zoneinfo import ZoneInfo
import requests

out=Path("etf-alpaca-status.json")
report={"checkedAt":dt.datetime.now(dt.timezone.utc).isoformat(),"state":"failed","checks":{},"rawDataPublished":False,"ordersSubmitted":False}
symbols=["SPY","BIL","AGG"]
start="2016-01-01"
end=(dt.datetime.now(ZoneInfo("America/New_York")).date()-dt.timedelta(days=1)).isoformat()
report.update(start=start,end=end,feed="sip",adjustment="all")
key=os.getenv("ALPACA_API_KEY","").strip()
secret=os.getenv("ALPACA_SECRET_KEY","").strip()
session=requests.Session()
session.headers.update({"APCA-API-KEY-ID":key,"APCA-API-SECRET-KEY":secret})
def get(url,params):
    for i in range(3):
        r=session.get(url,params=params,timeout=35,allow_redirects=False)
        if r.status_code==429 and i<2:
            time.sleep(15*(i+1));continue
        if r.status_code!=200:raise RuntimeError("HTTP_"+str(r.status_code))
        return r.json()
def bars(adj):
    rows={s:{} for s in symbols}
    p={"symbols":",".join(symbols),"timeframe":"1Day","start":start,"end":end+"T23:59:59-05:00","feed":"sip","adjustment":adj,"limit":1000,"sort":"asc"}
    tokens=set();pages=0
    while True:
        d=get("https://data.alpaca.markets/v2/stocks/bars",p)
        pages+=1
        for symbol,items in (d.get("bars") or {}).items():
            if symbol not in rows:raise ValueError("unexpected_symbol")
            for b in items:
                day=dt.datetime.fromisoformat(b["t"].replace("Z","+00:00")).astimezone(ZoneInfo("America/New_York")).date().isoformat()
                if day in rows[symbol] or not start<=day<=end:raise ValueError("duplicate_or_date")
                if not all(math.isfinite(float(b[k])) and float(b[k])>0 for k in ("c","v","vw")):raise ValueError("invalid_bar")
                rows[symbol][day]=b
        token=d.get("next_page_token")
        if not token:break
        if token in tokens or pages>50:raise ValueError("pagination")
        tokens.add(token);p["page_token"]=token
    report["checks"][adj]={"state":"pass","pages":pages,"symbols":{s:{"rows":len(v),"firstDate":min(v) if v else None,"lastDate":max(v) if v else None} for s,v in rows.items()}}
    return rows
try:
    if not key or not secret:raise RuntimeError("missing_repository_secret")
    raw=bars("raw")
    adj=bars("all")
    # Calendar query is read-only and targets the paper account host.
    calendar=get("https://paper-api.alpaca.markets/v2/calendar",{"start":start,"end":end})
    dates={x["date"] for x in calendar}
    if len(dates)<2400:raise ValueError("insufficient_calendar")
    report["checks"]["calendar"]={"state":"pass","sessions":len(dates),"firstDate":min(dates),"lastDate":max(dates)}
    pairs={}
    for s in symbols:
        r,a=raw[s],adj[s]
        overlap=set(r)&set(a)
        changed=sum(abs(float(r[d]["c"])-float(a[d]["c"]))>1e-6 for d in overlap)
        missing=len(dates-overlap)
        ok=bool(overlap) and set(r)==set(a)==dates and changed>0
        pairs[s]={"state":"pass" if ok else "incomplete","matchedSessions":len(overlap),"missingCalendarSessions":missing,"adjustedCloseDiffersSessions":changed}
    report["checks"]["matched"]=pairs
    report["state"]="sample_pass" if all(p["state"]=="pass" for p in pairs.values()) and report["checks"]["all"]["pages"]>1 else "sample_incomplete"
except Exception as e:
    msg=str(e)
    report["failure"]=msg if msg.startswith("HTTP_") or msg=="missing_repository_secret" else type(e).__name__
finally:
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print("Alpaca ETF metadata preflight:",report["state"],flush=True)
raise SystemExit(0 if report["state"]=="sample_pass" else 1)
