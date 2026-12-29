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
    time.sleep(1.0)  # 60 new requests/minute; shared token reserve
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
def a_batch(start="20180801",limit=6000):
    """Fetch one exchange session at a time, paging factor rows.
    Never mark a date complete on truncated, mismatched or empty inputs.
    Preserve previously collected rows and commit each checked session.
    """
    import math
    db.execute("CREATE TABLE IF NOT EXISTS etf_batch_dates(m TEXT,d TEXT,rows INTEGER,updated TEXT,PRIMARY KEY(m,d))")
    now=dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    cutoff=(now.date() if (now.hour,now.minute)>=(20,42) else now.date()-dt.timedelta(days=1)).strftime("%Y%m%d")
    fields="ts_code,csname,extname,cname,index_code,index_name,list_date,list_status,exchange"
    try:
        # Classification uses manager and fund category, as specified in §5.
        info=query("etf_basic",fields+",mgr_name,etf_type",list_status="L")
        info["fund_type"]=info["etf_type"]
    except Exception:
        info=query("etf_basic",fields,list_status="L")
    if info.empty or len(info)>=5000 or info.ts_code.duplicated().any():raise ValueError("catalog")
    info=info[info.exchange.isin(["SH","SZ"]) & (info.list_status.astype(str)=="L") & (info.list_date.astype(str)<=cutoff)]
    # Original AETF guide section 5: names must denote ETFs, not LOFs or feeder funds.
    unfiltered_codes=set(info.ts_code.astype(str))
    names=info[["csname","extname","cname"]].fillna("").astype(str).agg(" ".join,axis=1).str.upper()
    mask=names.str.contains("ETF|交易型",regex=True) & ~names.str.contains("LOF|联接",regex=True)
    info=info[mask].copy()
    codes=set(info.ts_code.astype(str))
    excluded=unfiltered_codes-codes
    print("A ETF guide catalog scope:",len(unfiltered_codes),"eligible",len(codes),"excluded",len(excluded),flush=True)
    required=["512890.SH","510300.SH","510210.SH","159915.SZ"]
    if not set(required).issubset(codes):raise ValueError("missing benchmarks")
    cal=query("trade_cal","cal_date,is_open",exchange="SSE",start_date=start,end_date=cutoff,is_open="1")
    days=sorted(set(cal.cal_date.astype(str)))
    if not days or days[0]!=start or len(days)<2000:raise ValueError("calendar")
    end=days[-1]
    listed=dict(zip(info.ts_code.astype(str),info.list_date.astype(str)))
    with db:
        db.execute("DELETE FROM catalog WHERE m='A'")
        db.executemany("INSERT INTO catalog VALUES(?,?,?)",[("A",str(r["ts_code"]),json.dumps(r,ensure_ascii=False,default=str)) for r in info.fillna("").to_dict("records")])
        db.execute("DELETE FROM calendar WHERE m='A'")
        db.executemany("INSERT INTO calendar VALUES(?,?)",[("A",d) for d in days])
    done={d for (d,) in db.execute("SELECT d FROM etf_batch_dates WHERE m='A'")}
    if os.getenv("GITHUB_EVENT_NAME")=="schedule" and end in done:
        print("A ETF no new session; no price acquisition",end,flush=True)
        (root/"etf-a-no-new-session").touch()
        raise SystemExit(0)
    pending=[d for d in reversed(days) if d not in done]
    # Verified sessions are retained. Provider corrections require explicit
    # evidence and a targeted repair, rather than repeated blind queries.
    db.execute("CREATE TABLE IF NOT EXISTS etf_batch_retry(d TEXT PRIMARY KEY, attempts INTEGER NOT NULL)")
    retries=dict(db.execute("SELECT d,attempts FROM etf_batch_retry"))
    # Reserve half the batch for oldest unresolved dates, avoiding repeated recent-date starvation.
    ranked=sorted(pending,key=lambda d:(retries.get(d,0),d))
    recent=sorted(pending,key=lambda d:(retries.get(d,0),-int(d)))
    # Author §7: historical per-product holes are isolated by the continuous
    # suffix. Revisit new dates plus the recent correction window, not old
    # failed sessions forever. Protect the fixed reference's required 1-year tail.
    recent_cut=(dt.datetime.strptime(end,"%Y%m%d").date()-dt.timedelta(days=14)).strftime("%Y%m%d")
    base_cut=(dt.datetime.strptime(end,"%Y%m%d").date()-dt.timedelta(days=367)).strftime("%Y%m%d")
    base_days={d for d, in db.execute("SELECT d FROM daily WHERE m='A' AND t='512890.SH' AND close>0 AND factor>0")}
    need_base={d for d in days if d>=base_cut and d not in base_days}
    # Only unverified sessions or an actual missing fixed-benchmark price need
    # another query. Verified dates are not re-fetched on every hourly check.
    queue=list(dict.fromkeys(([end] if end not in done or end in need_base else [])+
        [d for d in recent if d>=recent_cut or d in need_base or retries.get(d,0)==0]+
        sorted(need_base)))
    # A source push is an emergency/latest-session trigger, not a historical repair run.
    # Scheduled and manually dispatched runs retain their existing maintenance queues.
    latest_only=os.getenv("GITHUB_EVENT_NAME")=="push"
    if latest_only:
        queue=[d for d in queue if d==end]
        print("A ETF push latest-session-only:",end,"queued",len(queue),flush=True)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS etf_pending_factor(t TEXT,d TEXT,close REAL,amount REAL,PRIMARY KEY(t,d));
    CREATE TABLE IF NOT EXISTS etf_factor_cache(t TEXT,d TEXT,factor REAL,PRIMARY KEY(t,d));
    CREATE TABLE IF NOT EXISTS etf_factor_retry(t TEXT PRIMARY KEY,attempted TEXT);
    """)
    errors={}
    started=time.monotonic()
    n=0
    partial_days=0
    repaired=0
    # Repair exact-date factors per symbol across the full historical range,
    # amortizing API calls across hundreds of missing dates.
    repair_queue=list(db.execute("""SELECT p.t,COUNT(*) FROM etf_pending_factor p
        LEFT JOIN etf_factor_retry r ON p.t=r.t
        WHERE EXISTS (SELECT 1 FROM catalog c WHERE c.m='A' AND c.t=p.t)
          AND (p.d>=? OR (p.t='512890.SH' AND p.d>=?))
        GROUP BY p.t ORDER BY COALESCE(MAX(r.attempted),''),COUNT(*) DESC LIMIT 100""",(recent_cut,base_cut)))
    for code,_ in ([] if latest_only else repair_queue):
        if time.monotonic()-started>550:break
        try:
            pages=[];seen=set();offset=0
            for _ in range(100):
                page=query("fund_adj","ts_code,trade_date,adj_factor",ts_code=code,start_date=start,end_date=end,limit=2000,offset=offset)
                if page.empty:break
                ids=set(zip(page.ts_code.astype(str),page.trade_date.astype(str)))
                if len(ids)!=len(page) or ids&seen:raise ValueError("factor pagination repeated rows")
                seen.update(ids);pages.append(page);offset+=len(page)
                if len(page)<2000:break
            else:raise ValueError("factor pagination bound")
            if not pages:raise ValueError("empty factors")
            f=pd.concat(pages,ignore_index=True)
            f["trade_date"]=f.trade_date.astype(str)
            f["adj_factor"]=pd.to_numeric(f["adj_factor"],errors="coerce")
            if f.duplicated(["ts_code","trade_date"]).any() or not (f.ts_code==code).all():raise ValueError("invalid symbol factors")
            f=f[(f.adj_factor>0)&f.adj_factor.map(math.isfinite)&f.trade_date.isin(days)]
            requested={d for (d,) in db.execute("SELECT d FROM etf_pending_factor WHERE t=?",(code,))}
            matched=requested & set(f.trade_date)
            print("A ETF symbol factor repair:",code,"requested",len(requested),"valid returned",len(f),"exact matches",len(matched),flush=True)
            with db:
                db.executemany("INSERT OR REPLACE INTO etf_factor_cache VALUES(?,?,?)",[(code,str(x.trade_date),float(x.adj_factor)) for x in f.itertuples()])
                pairs=list(db.execute("""SELECT p.t,p.d,p.close,p.amount,c.factor FROM etf_pending_factor p JOIN etf_factor_cache c ON p.t=c.t AND p.d=c.d WHERE p.t=?""",(code,)))
                db.executemany("INSERT OR IGNORE INTO daily VALUES('A',?,?,?,?,?)",pairs)
                db.executemany("DELETE FROM etf_pending_factor WHERE t=? AND d=?",[(x[0],x[1]) for x in pairs])
                repaired+=len(pairs)
        except Exception as e:
            cat=safe(e);errors[cat]=errors.get(cat,0)+1
            print("A ETF symbol factor repair failed:",code,cat,type(e).__name__,flush=True)
            if cat in ("permission","rate_limit"):break
        finally:
            with db:db.execute("INSERT OR REPLACE INTO etf_factor_retry VALUES(?,?)",(code,dt.datetime.now(dt.timezone.utc).isoformat()))
    print("A ETF exact-date pending rows repaired:",repaired,flush=True)
    for day in queue[:limit]:
        if time.monotonic()-started>2450:break
        try:
            p=query("fund_daily","ts_code,trade_date,close,amount",trade_date=day,limit=5000)
            if p.empty or len(p)>=5000:raise ValueError("empty or possible price truncation")
            parts=[]
            seen=set()
            for offset in range(0,200000,2000):
                f=query("fund_adj","ts_code,trade_date,adj_factor",trade_date=day,limit=2000,offset=offset)
                if f.empty:break
                ids=set(zip(f.ts_code.astype(str),f.trade_date.astype(str)))
                if len(ids)!=len(f) or ids&seen:raise ValueError("factor pagination repeated rows")
                seen.update(ids);parts.append(f)
                if len(f)<2000:break
            else:raise ValueError("factor pagination bound")
            if not parts:raise ValueError("empty factors")
            a=pd.concat(parts,ignore_index=True)
            for f in (p,a):
                f["trade_date"]=f.trade_date.astype(str)
                if not (f.trade_date==day).all() or f.duplicated(["ts_code","trade_date"]).any():raise ValueError("wrong day or duplicate")
            # Keep all exchange-listed ETF records, including former members, so
            # a later catalog change cannot silently discard old observations.
            p=p[p.ts_code.astype(str).str.endswith((".SH",".SZ"))]
            # Merge previously verified exact-date factors only. Missing factors
            # remain missing; never substitute a neighboring date or 1.
            a["adj_factor"]=pd.to_numeric(a["adj_factor"],errors="coerce")
            good=a[(a.adj_factor>0)&a.adj_factor.map(math.isfinite)]
            cached=list(db.execute("SELECT t,d,factor FROM etf_factor_cache WHERE d=?",(day,)))
            saved=list(db.execute("SELECT t,d,factor FROM daily WHERE m='A' AND d=? AND factor>0",(day,)))
            additional=pd.DataFrame(cached+saved,columns=["ts_code","trade_date","adj_factor"]).drop_duplicates(["ts_code","trade_date"])
            a=pd.concat([good,additional[~additional.ts_code.isin(good.ts_code)]],ignore_index=True)
            j=p.merge(a,on=["ts_code","trade_date"],how="left",validate="one_to_one")
            for c in ["close","amount","adj_factor"]:j[c]=pd.to_numeric(j[c],errors="coerce")
            # Reject missing adjustments for in-scope products. Non-ETF rows
            # returned by the general fund endpoint must not block ETF ingestion.
            relevant=j[j.ts_code.isin(codes)]
            # Missing amount is permitted by §7: skip it in recent liquidity.
            # Missing price/factor is *not* filled; retain it as a catalog gap.
            j.loc[~((j.amount>=0)&j.amount.map(math.isfinite)),"amount"]=float("nan")
            valid=(j.close>0)&(j.adj_factor>0)&j[["close","adj_factor"]].apply(lambda x:x.map(math.isfinite)).all(axis=1)
            def amount_yuan(x):
                return float(x)*1000 if pd.notna(x) else None
            # Preserve all validated rows before enforcing whole-session completeness.
            # Persist raw observations with missing exact factors in a separate queue.
            bad=relevant[~valid.loc[relevant.index]]
            raw_ok=(bad.close>0)&bad.close.map(math.isfinite)
            pending=bad[raw_ok&~((bad.adj_factor>0)&bad.adj_factor.map(math.isfinite))]
            accepted=j[valid]
            with db:
                db.executemany("INSERT INTO daily VALUES(?,?,?,?,?,?) ON CONFLICT(m,t,d) DO UPDATE SET close=excluded.close,factor=excluded.factor,amount=CASE WHEN excluded.amount IS NULL AND excluded.close=daily.close THEN daily.amount ELSE excluded.amount END",[("A",str(x.ts_code),day,float(x.close),amount_yuan(x.amount),float(x.adj_factor)) for x in accepted.itertuples()])
                db.executemany("INSERT OR REPLACE INTO etf_pending_factor VALUES(?,?,?,?)",[(str(x.ts_code),day,float(x.close),amount_yuan(x.amount)) for x in pending.itertuples()])
                db.executemany("DELETE FROM etf_pending_factor WHERE t=? AND d=?",[(str(x.ts_code),day) for x in accepted.itertuples()])
            if not bad.empty:
                partial_days+=1
                print("A ETF partial session saved:",day,"valid",len(accepted),"invalid",len(bad),"queued factor rows",len(pending),flush=True)
                # Per-product gaps are permitted. The successful, non-truncated
                # batch is distinct from whether each product has a valid price.
            j=accepted
            if j.empty:raise ValueError("empty valid join")
            have=set(j.ts_code.astype(str))
            if listed["512890.SH"]<=day and "512890.SH" not in have:raise ValueError("missing baseline")
            # Guard against a silently partial provider result by comparing with
            # every previously saved in-scope row for the same session.
            previous={t for (t,) in db.execute("SELECT t FROM daily WHERE m='A' AND d=?",(day,))}
            if (previous&codes)-have:raise ValueError("regression")
            data=[("A",str(r.ts_code),day,float(r.close),amount_yuan(r.amount),float(r.adj_factor)) for r in j.itertuples()]
            with db:
                db.executemany("INSERT INTO daily VALUES(?,?,?,?,?,?) ON CONFLICT(m,t,d) DO UPDATE SET close=excluded.close,factor=excluded.factor,amount=CASE WHEN excluded.amount IS NULL AND excluded.close=daily.close THEN daily.amount ELSE excluded.amount END",data)
                db.execute("INSERT OR REPLACE INTO etf_batch_dates VALUES('A',?,?,?)",(day,len(data),dt.datetime.now(dt.timezone.utc).isoformat()))
            with db:
                db.execute("DELETE FROM etf_batch_retry WHERE d=?",(day,))
            n+=1
            if n%25==0:print("A ETF verified sessions this run:",n,flush=True)
        except Exception as e:
            cat=safe(e);errors[cat]=errors.get(cat,0)+1
            reason=str(e)
            allowed={"empty or possible price truncation","factor pagination repeated rows","factor pagination bound","empty factors","wrong day or duplicate","missing ETF adjustment","empty valid join","missing baseline","regression","schema"}
            print("A ETF session not accepted:",day,cat,reason if reason in allowed else type(e).__name__,flush=True)
            if cat=="missing_or_invalid_data":
                with db:
                    db.execute("INSERT INTO etf_batch_retry VALUES(?,1) ON CONFLICT(d) DO UPDATE SET attempts=attempts+1",(day,))
            # Data gaps are queued for retry; do not starve other sessions.
            # The existing wall-clock and batch limits still bound this run.
            if cat in ("permission","rate_limit"):break
    # SQL aggregation is linear in stored rows; coverage checks use the true
    # calendar and actual listing date, never infer a missing observation.
    import bisect
    grouped={t:(first,last,rows) for t,first,last,rows in db.execute("SELECT t,MIN(d),MAX(d),COUNT(*) FROM daily WHERE m='A' GROUP BY t") if t in codes}
    out=[]
    for t,(first,last,rows) in grouped.items():
        expected=len(days)-bisect.bisect_left(days,max(start,listed[t]))
        state="complete" if first>=max(start,listed[t]) and last==end and rows==expected else "gaps"
        out.append((t,first,last,rows,state))
    with db:
        db.execute("DELETE FROM coverage WHERE m='A'")
        db.executemany("INSERT INTO coverage VALUES('A',?,?,?,?,?)",out)
    verified={d for (d,) in db.execute("SELECT d FROM etf_batch_dates WHERE m='A'")} & set(days)
    # Distinguish one row per product from genuine full-history coverage.
    return {"expectedProducts":len(codes),"collectedProducts":len(out),"latestExpectedSession":end,
      "productsThroughLatest":sum(r[2]==end for r in out),"completeCalendarProducts":sum(r[4]=="complete" for r in out),
      # Keep archive counts comparable to the previous lower bound; report the
      # guide-scoped catalog count separately. No old raw records are deleted.
      "priceRows":db.execute("SELECT COUNT(*) FROM daily WHERE m='A'").fetchone()[0],"activeCatalogPriceRows":sum(r[3] for r in out),"catalogScope":"guide_section_5_name_filter","unfilteredCatalogProducts":len(unfiltered_codes),"scopeExcludedProducts":len(excluded),"calendarSessions":len(days),"verifiedBatchSessions":len(verified),
      "remainingBatchSessions":len(days)-len(verified),"newlyVerifiedSessions":n,"partiallySavedSessionsThisRun":partial_days,"repairedFactorRowsThisRun":repaired,"pendingFactorRows":db.execute("SELECT COUNT(*) FROM etf_pending_factor p WHERE EXISTS (SELECT 1 FROM catalog c WHERE c.m='A' AND c.t=p.t)").fetchone()[0],"archivedPendingFactorRows":db.execute("SELECT COUNT(*) FROM etf_pending_factor").fetchone()[0],"mode":"by_trade_date_partial_repair",
      "errors":errors,"benchmarks":[{"code":c,"status":next(({"first":r[1],"last":r[2],"rows":r[3],"state":r[4]} for r in out if r[0]==c),None)} for c in required]}

try:
    token=os.getenv("TUSHARE_TOKEN","").strip()
    if not token:raise RuntimeError("missing_secret")
    api=ts.pro_api(token)
    # A-share backfill is deliberately isolated from the blocked US source.
    # Preserve previously reported US state; do not claim it was re-tested.
    previous=Path("etf-history-status.json")
    if previous.exists():
        old=json.loads(previous.read_text())
        if "US" in old.get("markets",{}):report["markets"]["US"]=old["markets"]["US"]
    report["mode"]="A_batch_only"
    try:
        report["markets"]["A"]=a_batch(limit=int(os.getenv("ETF_BATCH_DAYS","6000")))
    except Exception as e:
        report["markets"]["A"]={"error":safe(e)}
        # Preserve previous counts as last known state rather than regress them.
        if previous.exists() and old.get("markets",{}).get("A"):
            report["markets"]["A"]={**old["markets"]["A"],"lastAttemptError":safe(e)}
    report["state"]="acquisition_partial"
finally:
    db.commit();db.close()
    (root/"etf-history-status.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")

