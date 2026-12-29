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
GROUPS=int(os.getenv("US_ETF_GROUPS","60"))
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
def bars(s,syms,end,adj,start=START):
    result={t:{} for t in syms}
    p=dict(symbols=",".join(syms),timeframe="1Day",start=start,
           end=min(dt.datetime.combine(dt.date.fromisoformat(end),dt.time(23,59,59),NY),dt.datetime.now(NY)-dt.timedelta(minutes=30)).isoformat(),
           feed="sip",adjustment=adj,limit=10000,sort="asc")
    seen=set()
    while True:
        d=get(s,"https://data.alpaca.markets/v2/stocks/bars",p)
        for t,items in (d.get("bars") or {}).items():
            if t not in result:raise DataError("unexpected_symbol")
            for b in items:
                day=dt.datetime.fromisoformat(b["t"].replace("Z","+00:00")).astimezone(NY).date().isoformat()
                if day in result[t] or not start<=day<=end or not positive(b["c"]):raise DataError("invalid_bar")
                if adj=="raw":
                    # Guide §2/3: unadjusted closing price times traded shares.
                    # Do not mix the legacy VWAP-based amount with this series.
                    try:
                        v=float(b["v"]);close=float(b["c"])
                        amount=v*close if math.isfinite(v) and v>=0 and positive(close) else None
                    except (ValueError,TypeError,KeyError):amount=None
                    result[t][day]=(float(b["c"]),amount)
                else:result[t][day]=float(b["c"])
        token=d.get("next_page_token")
        if not token:break
        if token in seen or len(seen)>150:raise DataError("pagination")
        seen.add(token);p["page_token"]=token
    return result

def merge_increment(old,raw,adj,start):
    """Preserve history; only rebase when all overlapping adjusted closes agree."""
    if not old:return {d:(v[0],v[1],adj[d]) for d,v in raw.items()} if raw and set(raw)==set(adj) else None
    overlap=[d for d in sorted(old) if d>=start]
    if not overlap or not set(overlap).issubset(raw) or set(raw)!=set(adj):return None
    ratios=[]
    for d in overlap:
        c,amt,p=old[d]
        if not p or not positive(p) or not math.isclose(c,raw[d][0],rel_tol=1e-7,abs_tol=1e-7):return None
        ratios.append(adj[d]/p)
    ratio=ratios[-1]
    if not all(math.isclose(x,ratio,rel_tol=1e-5,abs_tol=1e-8) for x in ratios):return None
    out={d:(c,amt,p*ratio) for d,(c,amt,p) in old.items() if d<start}
    out.update({d:(c,amt if amt is not None else old.get(d,(None,None,None))[1] if old.get(d,(None,None,None))[0]==c else None,adj[d]) for d,(c,amt) in raw.items()})
    return out

def completed_sessions(calendar, now):
    # Official calendar close (including half-days), plus one hour for SIP delivery.
    return sorted({r['date'] for r in calendar if dt.datetime.combine(dt.date.fromisoformat(r['date']),dt.time.fromisoformat(r['close']),NY)+dt.timedelta(hours=1)<=now})

def main():
    db=sqlite3.connect(ROOT/"etf-us-history.sqlite")
    db.executescript("""CREATE TABLE IF NOT EXISTS daily(t TEXT,d TEXT,close REAL,amount REAL,adj_close REAL,PRIMARY KEY(t,d));
CREATE TABLE IF NOT EXISTS catalog(t TEXT PRIMARY KEY,listed TEXT,info TEXT);
CREATE TABLE IF NOT EXISTS calendar(d TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS coverage(t TEXT PRIMARY KEY,first TEXT,last TEXT,rows INTEGER,state TEXT,checked TEXT);
CREATE TABLE IF NOT EXISTS attempts(t TEXT PRIMARY KEY,day TEXT,state TEXT);
CREATE TABLE IF NOT EXISTS repair_attempts(t TEXT PRIMARY KEY,attempted_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS author_turnover(t TEXT,d TEXT,amount REAL,PRIMARY KEY(t,d));
CREATE TABLE IF NOT EXISTS author_turnover_checks(t TEXT PRIMARY KEY,day TEXT NOT NULL);
""")
    rep=dict(state="partial",source="Alpaca SIP all-adjusted; separate author raw close x volume; Tushare ETF catalog",checkedAt=dt.datetime.now(dt.timezone.utc).isoformat(),rawDataPublished=False,dashboardReady=False,ordersSubmitted=False,errors={})
    syms={}
    dates=[]
    n=0
    try:
        key=os.getenv("ALPACA_API_KEY","").strip();secret=os.getenv("ALPACA_SECRET_KEY","").strip()
        if not key or not secret:raise DataError("missing_secret")
        sess=requests.Session()
        sess.headers.update({"APCA-API-KEY-ID":key,"APCA-API-SECRET-KEY":secret})
        now=dt.datetime.now(NY)
        cal=get(sess,"https://paper-api.alpaca.markets/v2/calendar",{"start":START,"end":now.date().isoformat()})
        dates=completed_sessions(cal,now)
        if len(dates)<2400:raise DataError("calendar_incomplete")
        end=dates[-1];date_set=set(dates)
        archived_end=db.execute("SELECT MIN(last) FROM coverage WHERE t IN ('SPY','BIL','AGG') HAVING COUNT(*)=3").fetchone()
        archived_end=archived_end[0] if archived_end else None
        if archived_end is None or end>archived_end:
            # A completed calendar session is not yet proof the vendor has both actual prices.
            raw=bars(sess,BASE,end,"raw",end); adjusted=bars(sess,BASE,end,"all",end)
            if not all(end in raw[t] and raw[t][end][1] is not None and end in adjusted[t] for t in BASE):
                raise DataError("latest_session_source_not_ready")
        elif os.getenv("GITHUB_EVENT_NAME")=="schedule":
            print("US ETF no new session; no price acquisition",end,flush=True)
            (ROOT/"etf-us-no-new-session").touch()
            return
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
            if not {"SPY","BIL"}.issubset(found) or len(found)<1000:raise DataError("catalog_baseline_missing")
            with db:
                db.execute("DELETE FROM catalog")
                db.executemany("INSERT INTO catalog VALUES(?,?,?)",[(t,*v) for t,v in found.items()])
            rep["catalogState"]="fresh"
        except Exception as e:
            rep["catalogState"]="cached";rep["catalogError"]=safe(e)
        syms=dict(db.execute("SELECT t,listed FROM catalog"))
        if not {"SPY","BIL"}.issubset(syms):raise DataError("no_valid_catalog")
        with db:
            db.execute("DELETE FROM calendar")
            db.executemany("INSERT INTO calendar VALUES(?)",[(d,) for d in dates])
        cov={t:(last,state) for t,last,state in db.execute("SELECT t,last,state FROM coverage")}
        attempted={t:day for t,day in db.execute("SELECT t,day FROM attempts")}
        # Original §3: still-active ETF, earliest price at least three calendar
        # years before T, recent liquidity only. Listing date is used only to
        # safely skip products listed later; actual first-price is audited below.
        td=dt.date.fromisoformat(end)
        try: minimum=td.replace(year=td.year-3).isoformat()
        except ValueError: minimum=td.replace(year=td.year-3,day=28).isoformat()
        scope=[t for t in syms if t in BASE or syms[t]<=minimum]
        recent_start=(td-dt.timedelta(days=91)).isoformat()
        checked=dict(db.execute("SELECT t,day FROM author_turnover_checks"))
        recent=[t for t in scope if checked.get(t)!=end]
        recent.sort(key=lambda t:(t not in BASE,t))
        rep.update(liquidityScopeProducts=len(scope),liquidityRefreshQueued=len(recent),liquidityRefreshAttempted=0)
        for j in range(0,len(recent),BATCH):
            group=recent[j:j+BATCH]
            try:
                starts={t:max(recent_start,(dt.date.fromisoformat(checked[t])-dt.timedelta(days=14)).isoformat()) if checked.get(t) else recent_start for t in group}
                current={}
                for st in sorted(set(starts.values())):
                    current.update(bars(sess,[t for t in group if starts[t]==st],end,"raw",st))
            except Exception as e:
                cat=safe(e);rep["errors"][cat]=rep["errors"].get(cat,0)+1
                print("Author 91-day turnover request interrupted:",cat,flush=True);break
            with db:
                for t in group:
                    db.executemany("INSERT OR REPLACE INTO author_turnover VALUES(?,?,?)",[(t,d,v[1]) for d,v in current[t].items()])
                    # A successful empty response means no actual observations;
                    # report it, never invent a value or repeatedly re-fetch history.
                    db.execute("INSERT OR REPLACE INTO author_turnover_checks VALUES(?,?)",(t,end))
            rep["liquidityRefreshAttempted"]+=len(group)
        # Only refresh missing/stale prices for the relevant universe; an old
        # calendar gap is not a failed author window and never triggers a blind retry.
        liquidity=dict(db.execute("SELECT t,AVG(amount) FROM author_turnover WHERE d>? GROUP BY t",(recent_start,)))
        checked=dict(db.execute("SELECT t,day FROM author_turnover_checks"))
        scope=[t for t in scope if t in BASE or checked.get(t)==end and (liquidity.get(t) or 0)>=1000000]
        todo=[t for t in scope if attempted.get(t)!=end and (t not in cov or not cov[t][0] or cov[t][0]<end)]
        todo.sort(key=lambda t:(t not in BASE,t in cov,cov.get(t,("",))[0] or "",t))
        repair_set=set()
        rep.update(freshQueueProducts=len(todo),repairEligibleProducts=0,repairQueuedProducts=0,repairAttemptedProducts=0,turnoverRowsRecovered=0,incrementalProducts=0,fullRefreshProducts=0)
        for i in range(0,min(len(todo),BATCH*GROUPS),BATCH):
            group=todo[i:i+BATCH]
            retrying=[t for t in group if t in repair_set]
            if retrying:
                stamp=dt.datetime.now(dt.timezone.utc).isoformat()
                with db:db.executemany("INSERT OR REPLACE INTO repair_attempts VALUES(?,?)",[(t,stamp) for t in retrying])
                rep["repairAttemptedProducts"]+=len(retrying)
            try:
                starts={t:max(START,(dt.date.fromisoformat(cov[t][0])-dt.timedelta(days=14)).isoformat()) if t in cov and cov[t][0] else START for t in group}
                raw={};adj={}
                for st in sorted(set(starts.values())):
                    sub=[t for t in group if starts[t]==st]
                    raw.update(bars(sess,sub,end,"raw",st))
                    adj.update(bars(sess,sub,end,"all",st))
            except Exception as e:
                cat=safe(e);rep["errors"][cat]=rep["errors"].get(cat,0)+1
                print("US batch interrupted:",cat,flush=True);break
            for t in group:
                r,a=raw[t],adj[t]
                old_values={d:(c,amount,p) for d,c,amount,p in db.execute("SELECT d,close,amount,adj_close FROM daily WHERE t=?",(t,))}
                expected={d for d in dates if d>=max(START,syms[t])}
                merged=merge_increment(old_values,r,a,starts[t])
                full=starts[t]==START
                if merged is None and not full:
                    try:
                        r=bars(sess,[t],end,"raw")[t];a=bars(sess,[t],end,"all")[t];full=True
                    except Exception as e:
                        cat=safe(e);rep["errors"][cat]=rep["errors"].get(cat,0)+1
                        continue
                if full:
                    merged={d:(c,amount if amount is not None else old_values.get(d,(None,None,None))[1] if old_values.get(d,(None,None,None))[0]==c else None,a[d]) for d,(c,amount) in r.items()} if r and set(r)==set(a) and set(old_values).issubset(r) else None
                if not merged or not set(merged).issubset(date_set) or not set(old_values).issubset(merged):
                    state="no_bars" if not r else "unmatched_or_regression"
                    rep["errors"][state]=rep["errors"].get(state,0)+1
                    continue
                state="complete" if set(merged)==expected else "gaps"
                with db:
                    db.executemany("INSERT OR REPLACE INTO author_turnover VALUES(?,?,?)",[(t,d,v[1]) for d,v in r.items() if d>recent_start and v[1] is not None])
                    values=[(t,d,*v) for d,v in sorted(merged.items()) if old_values.get(d)!=v]
                    db.executemany("INSERT OR REPLACE INTO daily VALUES(?,?,?,?,?)",values)
                    db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?,?)",(t,min(merged),max(merged),len(merged),state,end))
                    if max(merged)==end:db.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,?)",(t,end,state))
                rep["fullRefreshProducts" if full else "incrementalProducts"]+=1
                n+=1
            print("US groups processed:",i//BATCH+1,"symbols persisted this run:",n,flush=True)
            if time.monotonic()>DEADLINE:break
    except Exception as e:
        rep["failure"]=safe(e)
        if safe(e) =="latest_session_source_not_ready":
            # Stop before publishing a replacement archive/status with an unverified date.
            raise
    finally:
        rows=[r for r in db.execute("SELECT t,first,last,rows,state FROM coverage") if r[0] in syms]
        latest=dates[-1] if dates else None
        # Archive counts must use the same universe as the restore guard; catalog changes must not erase history.
        rep["archivePriceRows"]=db.execute("SELECT COUNT(*) FROM daily").fetchone()[0]
        rep["activeCatalogPriceRows"]=sum(r[3] for r in rows)
        rep["missingTurnoverRows"]=db.execute("SELECT COUNT(*) FROM daily WHERE amount IS NULL").fetchone()[0]
        rep.update(expectedProducts=len(syms),collectedProducts=len(rows),completeCalendarProducts=sum(r[4]=="complete" and r[2]==latest for r in rows),productsThroughLatest=sum(r[2]==latest for r in rows),priceRows=rep["archivePriceRows"],latestExpectedSession=latest,calendarSessions=len(dates),newlyPersistedProducts=n,historyStart=START,benchmarks=[{"code":t,"status":next((dict(first=r[1],last=r[2],rows=r[3],state=r[4]) for r in rows if r[0]==t),None)} for t in BASE])
        rep["authorLiquidityChecksAtLatest"]=db.execute("SELECT COUNT(*) FROM author_turnover_checks WHERE day=?",(latest,)).fetchone()[0] if latest else 0
        rep["authorTurnoverRowsRecent"]=db.execute("SELECT COUNT(*) FROM author_turnover WHERE d>? AND amount IS NOT NULL",((dt.date.fromisoformat(latest)-dt.timedelta(days=91)).isoformat(),)).fetchone()[0] if latest else 0
        # Guide sections 2-3: only recent 91-calendar-day raw close x volume
        # matters to liquidity eligibility. Do not turn all archived NULL amounts
        # into a repair queue; separate observed NULLs from legitimate no bars.
        if latest:
            cutoff=(dt.date.fromisoformat(latest)-dt.timedelta(days=91)).isoformat()
            current_checked=db.execute("SELECT COUNT(*) FROM author_turnover_checks q JOIN catalog c ON c.t=q.t WHERE q.day=?",(latest,)).fetchone()[0]
            recent_counts=db.execute("""SELECT COUNT(*),COUNT(a.amount),COUNT(DISTINCT CASE WHEN a.amount IS NOT NULL THEN a.t END)
                FROM author_turnover a JOIN author_turnover_checks q ON q.t=a.t
                JOIN catalog c ON c.t=a.t WHERE q.day=? AND a.d>?""",(latest,cutoff)).fetchone()
            rep["authorRecentLiquidityAudit"]={"asof":latest,"exclusiveStart":cutoff,
                "currentCatalogProductsChecked":current_checked,"actualRawRows":recent_counts[0],
                "validTurnoverRows":recent_counts[1],"missingAmountInActualRows":recent_counts[0]-recent_counts[1],
                "productsWithValidRecentTurnover":recent_counts[2],
                "productsCheckedWithoutValidRecentTurnover":current_checked-recent_counts[2],
                "archiveNullAmountsAreNotAuthorAcceptanceGate":True}
        rep["state"]="archive_acquired_not_author_window_validated"
        db.commit();db.close()
        (ROOT/"etf-us-history-status.json").write_text(json.dumps(rep,indent=2,ensure_ascii=False))
        print("US coverage:",rep["collectedProducts"],"/",rep["expectedProducts"],"records:",rep["priceRows"],flush=True)
if __name__=="__main__":main()

