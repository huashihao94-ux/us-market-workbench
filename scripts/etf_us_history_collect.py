"""Read-only Alpaca SIP ETF acquisition. Independent encrypted US database."""
import datetime as dt,json,math,os,re,sqlite3,time
from pathlib import Path
from zoneinfo import ZoneInfo
import requests,tushare as ts

ROOT=Path(os.environ["RUNNER_TEMP"])
START="2016-01-01"
NY=ZoneInfo("America/New_York")
BASE=("SPY","BIL","AGG")
DEADLINE=time.monotonic()+2100
BATCH=100
GROUPS=int(os.getenv("US_ETF_GROUPS","8"))
class DataError(Exception):pass
def positive(v):return math.isfinite(float(v)) and float(v)>0
def safe(e):return str(e) if isinstance(e,DataError) else type(e).__name__
def get(s,url,p):
    for i in range(4):
        if time.monotonic()>DEADLINE:raise DataError("time_budget")
        time.sleep(.45)
        try:
            r=s.get(url,params=p,timeout=(10,45),allow_redirects=False)
            if r.status_code==200:return r.json()
            if r.status_code in (429,500,502,503,504) and i<3:
                time.sleep(10*(i+1));continue
            raise DataError("HTTP_"+str(r.status_code))
        except requests.RequestException:
            if i==3:raise DataError("network_retry_exhausted")
            time.sleep(5*(i+1))
    raise DataError("retry_exhausted")
def bars(s,syms,end,adj):
    result={t:{} for t in syms}
    p=dict(symbols=",".join(syms),timeframe="1Day",start=START,
           end=min(dt.datetime.combine(dt.date.fromisoformat(end),dt.time(23,59,59),NY),dt.datetime.now(NY)-dt.timedelta(minutes=30)).isoformat(),
           feed="sip",adjustment=adj,limit=10000,sort="asc")
    seen=set()
    while True:
        d=get(s,"https://data.alpaca.markets/v2/stocks/bars",p)
        for t,items in (d.get("bars") or {}).items():
            if t not in result:raise DataError("unexpected_symbol")
            for b in items:
                day=dt.datetime.fromisoformat(b["t"].replace("Z","+00:00")).astimezone(NY).date().isoformat()
                if day in result[t] or not START<=day<=end or not positive(b["c"]):raise DataError("invalid_bar")
                if adj=="raw":
                    # A valid close may coexist with an unavailable VWAP. Preserve
                    # the price, record unknown turnover as NULL (not zero).
                    try:
                        v=float(b["v"]);vw=float(b["vw"])
                        amount=v*vw if math.isfinite(v) and v>=0 and positive(vw) else None
                    except (ValueError,TypeError,KeyError):amount=None
                    result[t][day]=(float(b["c"]),amount)
                else:result[t][day]=float(b["c"])
        token=d.get("next_page_token")
        if not token:break
        if token in seen or len(seen)>150:raise DataError("pagination")
        seen.add(token);p["page_token"]=token
    return result

def main():
    db=sqlite3.connect(ROOT/"etf-us-history.sqlite")
    db.executescript("""CREATE TABLE IF NOT EXISTS daily(t TEXT,d TEXT,close REAL,amount REAL,adj_close REAL,PRIMARY KEY(t,d));
CREATE TABLE IF NOT EXISTS catalog(t TEXT PRIMARY KEY,listed TEXT,info TEXT);
CREATE TABLE IF NOT EXISTS calendar(d TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS coverage(t TEXT PRIMARY KEY,first TEXT,last TEXT,rows INTEGER,state TEXT,checked TEXT);
CREATE TABLE IF NOT EXISTS attempts(t TEXT PRIMARY KEY,day TEXT,state TEXT);
CREATE TABLE IF NOT EXISTS repair_attempts(t TEXT PRIMARY KEY,attempted_at TEXT NOT NULL);
""")
    rep=dict(state="partial",source="Alpaca SIP all-adjusted / raw VWAP x volume; Tushare ETF catalog",checkedAt=dt.datetime.now(dt.timezone.utc).isoformat(),rawDataPublished=False,dashboardReady=False,ordersSubmitted=False,errors={})
    syms={}
    dates=[]
    n=0
    try:
        key=os.getenv("ALPACA_API_KEY","").strip();secret=os.getenv("ALPACA_SECRET_KEY","").strip()
        if not key or not secret:raise DataError("missing_secret")
        sess=requests.Session()
        sess.headers.update({"APCA-API-KEY-ID":key,"APCA-API-SECRET-KEY":secret})
        now=dt.datetime.now(NY)
        end=(now.date() if now.hour>=20 else now.date()-dt.timedelta(days=1)).isoformat()
        cal=get(sess,"https://paper-api.alpaca.markets/v2/calendar",{"start":START,"end":end})
        dates=sorted({r["date"] for r in cal})
        if len(dates)<2400:raise DataError("calendar_incomplete")
        end=dates[-1];date_set=set(dates)
        # Refresh catalog from existing Tushare subscription; keep authenticated
        # prior catalog if transient provider outage, explicitly mark stale.
        try:
            token=os.getenv("TUSHARE_TOKEN","").strip()
            if not token:raise DataError("catalog_secret_missing")
            f=ts.pro_api(token).query("us_etf_basic",fields="ts_code,enname,list_date,list_status,exchange",list_status="L")
            if f is None or len(f)<1000 or len(f)>=6000:raise DataError("catalog_truncated")
            found={}
            for r in f.fillna("").to_dict("records"):
                t=str(r["ts_code"]).upper().strip()
                if str(r["exchange"]).upper() not in {"NASDAQ","NYSE","NYSEARCA","BZX","NYSEAMERICAN","NYSE AMERICAN"}:continue
                if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,14}",t):continue
                listed=str(r["list_date"]).replace("-","")
                if not re.fullmatch(r"\d{8}",listed):continue
                listed=dt.datetime.strptime(listed,"%Y%m%d").date().isoformat()
                if listed<=end:found[t]=(listed,json.dumps(r,ensure_ascii=False,default=str))
            if not set(BASE).issubset(found) or len(found)<1000:raise DataError("catalog_baseline_missing")
            with db:
                db.execute("DELETE FROM catalog")
                db.executemany("INSERT INTO catalog VALUES(?,?,?)",[(t,*v) for t,v in found.items()])
            rep["catalogState"]="fresh"
        except Exception as e:
            rep["catalogState"]="cached";rep["catalogError"]=safe(e)
        syms=dict(db.execute("SELECT t,listed FROM catalog"))
        if not set(BASE).issubset(syms):raise DataError("no_valid_catalog")
        with db:
            db.execute("DELETE FROM calendar")
            db.executemany("INSERT INTO calendar VALUES(?)",[(d,) for d in dates])
        cov={t:(last,state) for t,last,state in db.execute("SELECT t,last,state FROM coverage")}
        attempted={t:day for t,day in db.execute("SELECT t,day FROM attempts")}
        # First fill new symbols, then refresh oldest complete histories. Skip
        # repeated failures on the same date only, so one missing symbol cannot block.
        todo=[t for t in syms if attempted.get(t)!=end and (t not in cov or cov[t][0]!=end or cov[t][1]!="complete")]
        todo.sort(key=lambda t:(0 if t in BASE else 1,0 if t not in cov else 1,cov.get(t,("",))[0],t))
        # A failed or gapped symbol must not be frozen until the next market session.
        # Allow a bounded repair batch per run, at most once per symbol per 24h.
        # Also revisit known missing turnover even when its price calendar is complete.
        retry_cutoff=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=24)).isoformat()
        repair_at=dict(db.execute("SELECT t,attempted_at FROM repair_attempts"))
        missing_amount={t:n for t,n in db.execute("SELECT t,COUNT(*) FROM daily WHERE amount IS NULL GROUP BY t")}
        fresh=set(todo)
        retry=[t for t in syms if t not in fresh and (t not in cov or cov[t][0]!=end or cov[t][1]!="complete" or missing_amount.get(t,0)>0) and repair_at.get(t,"")<retry_cutoff]
        retry.sort(key=lambda t:(0 if t not in cov else 1 if cov[t][1]!="complete" else 2,repair_at.get(t,""),-missing_amount.get(t,0),t))
        # Only use spare capacity; no impact on new-symbol or new-session collection.
        repair=retry[:min(BATCH,max(0,BATCH*GROUPS-len(todo)))]
        todo.extend(repair)
        repair_set=set(repair)
        rep.update(freshQueueProducts=len(fresh),repairEligibleProducts=len(retry),repairQueuedProducts=len(repair),repairAttemptedProducts=0,turnoverRowsRecovered=0)
        print("US queues: fresh",len(fresh),"repair eligible",len(retry),"repair queued",len(repair),flush=True)
        for i in range(0,min(len(todo),BATCH*GROUPS),BATCH):
            group=todo[i:i+BATCH]
            retrying=[t for t in group if t in repair_set]
            if retrying:
                stamp=dt.datetime.now(dt.timezone.utc).isoformat()
                with db:db.executemany("INSERT OR REPLACE INTO repair_attempts VALUES(?,?)",[(t,stamp) for t in retrying])
                rep["repairAttemptedProducts"]+=len(retrying)
            try:
                raw=bars(sess,group,end,"raw")
                adj=bars(sess,group,end,"all")
            except Exception as e:
                cat=safe(e);rep["errors"][cat]=rep["errors"].get(cat,0)+1
                print("US batch interrupted:",cat,flush=True);break
            for t in group:
                r,a=raw[t],adj[t]
                old_values={d:(c,amount) for d,c,amount in db.execute("SELECT d,close,amount FROM daily WHERE t=?",(t,))}
                old_dates=set(old_values)
                expected={d for d in dates if d>=max(START,syms[t])}
                if not r or set(r)!=set(a) or not set(r).issubset(date_set) or not old_dates.issubset(r):
                    state="no_bars" if not r else "unmatched_or_regression"
                    rep["errors"][state]=rep["errors"].get(state,0)+1
                    with db:db.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,?)",(t,end,state))
                    continue
                state="complete" if set(r)==expected else "gaps"
                # Preserve an already authenticated turnover value if the new
                # response omits it and the raw close is unchanged. Never infer
                # missing amounts from adjacent dates or an adjusted price.
                values=[]
                for d in sorted(r):
                    close,amount=r[d]
                    if d in old_values:
                        old_close,old_amount=old_values[d]
                        if amount is None and old_amount is not None and close==old_close:amount=old_amount
                        elif amount is not None and old_amount is None:rep["turnoverRowsRecovered"]+=1
                    values.append((t,d,close,amount,a[d]))
                with db:
                    db.execute("DELETE FROM daily WHERE t=?",(t,))
                    db.executemany("INSERT INTO daily VALUES(?,?,?,?,?)",values)
                    db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?,?)",(t,min(r),max(r),len(r),state,end))
                    db.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,?)",(t,end,state))
                n+=1
            print("US groups processed:",i//BATCH+1,"symbols persisted this run:",n,flush=True)
            if time.monotonic()>DEADLINE:break
    except Exception as e:rep["failure"]=safe(e)
    finally:
        rows=[r for r in db.execute("SELECT t,first,last,rows,state FROM coverage") if r[0] in syms]
        latest=dates[-1] if dates else None
        # Archive counts must use the same universe as the restore guard; catalog changes must not erase history.
        rep["archivePriceRows"]=db.execute("SELECT COUNT(*) FROM daily").fetchone()[0]
        rep["activeCatalogPriceRows"]=sum(r[3] for r in rows)
        rep["missingTurnoverRows"]=db.execute("SELECT COUNT(*) FROM daily WHERE amount IS NULL").fetchone()[0]
        rep.update(expectedProducts=len(syms),collectedProducts=len(rows),completeCalendarProducts=sum(r[4]=="complete" and r[2]==latest for r in rows),productsThroughLatest=sum(r[2]==latest for r in rows),priceRows=rep["archivePriceRows"],latestExpectedSession=latest,calendarSessions=len(dates),newlyPersistedProducts=n,historyStart=START,benchmarks=[{"code":t,"status":next((dict(first=r[1],last=r[2],rows=r[3],state=r[4]) for r in rows if r[0]==t),None)} for t in BASE])
        if syms and rep["completeCalendarProducts"]==len(syms):rep["state"]="history_complete"
        db.commit();db.close()
        (ROOT/"etf-us-history-status.json").write_text(json.dumps(rep,indent=2,ensure_ascii=False))
        print("US coverage:",rep["collectedProducts"],"/",rep["expectedProducts"],"records:",rep["priceRows"],flush=True)
if __name__=="__main__":main()
