"""Full-history archive gates and independent query-axis dividend reconciliation.

No licensed row or security identifier is printed. Raw issues and evidence are
saved only in authenticated encrypted SQLite artifacts. Agreement of two Tushare
query axes is not proof of completeness against exchange filings.
"""
from collections import Counter, defaultdict
from pathlib import Path
import argparse, hashlib, json, math, os, sqlite3
import pandas as pd
from smallcap_v2_bulk_collect import restore, encrypt, FIELDS, bulk_query
from smallcap_v2_2024_minimal_research import lift, metadata, present
from smallcap_v2_offline_audit import candidate, METRICS, ORIGINAL_TYPES
from smallcap_v2_warmup import positive

LO, HI = "20111231", "20261130"
DIV_PARTS = ("2007-2011", "2012-2016", "2017-2021", "2022-2026")

def board(c):
    return isinstance(c,str) and c.endswith((".SH",".SZ",".BJ")) and c[:3] not in {"200","900","689"}

def dated(db, endpoint, day):
    rows=db.execute("SELECT raw,rows FROM source_data WHERE endpoint=? AND query_key=?",(endpoint,day)).fetchall()
    if len(rows)!=1: return None
    arr=json.loads(rows[0][0])
    if len(arr)!=rows[0][1]: raise ValueError("archive count mismatch")
    return arr

def ledger(path):
    db=sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS issues(kind TEXT, mark TEXT, code TEXT, detail TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS evidence(code TEXT PRIMARY KEY, status TEXT, payload TEXT)")
    return db

def problem(db,counts,kind,mark,code="",detail=""):
    counts[kind]+=1
    db.execute("INSERT INTO issues VALUES(?,?,?,?)",(kind,mark,code,detail))

def listing_map(meta):
    listing=defaultdict(set); industry=defaultdict(set); raw_codes=set()
    for row in meta["listing"]:
        raw=row.get("ts_code"); a,b=row.get("list_date"),row.get("delist_date")
        if board(raw) and present(a) and (not b or (present(b) and a<=b)):
            listing[lift(raw)].add((a,b or ""))
            if a<=HI and (not b or b>LO): raw_codes.add(raw)
    for name,rows in meta["industryIntervals"].items():
        for row in rows:
            raw=row.get("ts_code");a,b=row.get("in_date"),row.get("out_date")
            if board(raw) and present(a) and (not b or present(b)):
                industry[lift(raw)].add((a,b or "",name))
    return listing,industry,raw_codes

def market_audit(db, evidence, counts, part, meta):
    days=[x[0] for x in db.execute("SELECT query_key FROM source_data WHERE endpoint='daily' ORDER BY query_key")]
    if not days: raise ValueError("market archive empty")
    official=bulk_query(os.environ["TUSHARE_TOKEN"],"trade_cal",exchange="SSE",
                start_date=part[:4]+"0101",end_date=min(part[-4:]+"1231",HI),is_open="1",fields="cal_date,is_open")
    expected=set(official.cal_date.astype(str))
    if not expected or len(expected)!=len(official) or len(expected)>=6000: raise ValueError("invalid official calendar")
    for ep in ("daily","daily_basic","adj_factor"):
        found={x[0] for x in db.execute("SELECT query_key FROM source_data WHERE endpoint=? AND query_key<=?",(ep,HI))}
        for d in sorted(expected-found): problem(evidence,counts,"missingCalendarPartition",d,detail=ep)
        counts[ep+"CalendarPartitions"]+=len(found&expected)
    listing,industry,_=listing_map(meta)
    days=[d for d in days if d<=HI]
    month_ends={d[:6]:d for d in days}
    caps={}
    for d in days:
        original={ep:dated(db,ep,d) for ep in ("daily","daily_basic","adj_factor")}
        if any(v is None for v in original.values()):
            continue
        sets={}
        for ep,rows in original.items():
            keys={}
            for row in rows:
                code=row.get("ts_code")
                if not board(code): continue
                if row.get("trade_date")!=d or code in keys:
                    problem(evidence,counts,"duplicateOrWrongMarketKey",d,code,ep)
                    continue
                keys[code]=row
            sets[ep]=keys
        quotes={c:r for c,r in sets["daily"].items() if positive(r.get("close")) and positive(r.get("vol"))
                and (not c.endswith(".BJ") or d>="20211115")}
        adj=sets["adj_factor"]
        counts["positiveQuoteRows"]+=len(quotes)
        for code in quotes:
            if code not in adj or not positive(adj[code].get("adj_factor")):
                problem(evidence,counts,"quoteWithoutPositiveSameRawCodeFactor",d,code)
        for code,row in sets["daily_basic"].items():
            if positive(row.get("total_mv")): caps[lift(code)]=d
        if d!=month_ends[d[:6]]: continue
        counts["signalMonths"]+=1
        for code,intervals in listing.items():
            if code.endswith(".BJ") and d<"20211115":continue
            active=[a for a,b in intervals if a<=d and (not b or d<b)]
            if not active:continue
            if len(active)!=1:
                problem(evidence,counts,"ambiguousListingAtSignal",d,code)
                continue
            counts["activeListingSignalRows"]+=1
            if caps.get(code,"")<active[0]:
                problem(evidence,counts,"noPositiveCapInThisShardSinceListing",d,code,
                        "needs prior-shard check; not yet a certified missing cap")
            ind={name for a,b,name in industry[code] if a<=d and (not b or d<b)}
            if len(ind)!=1:
                problem(evidence,counts,"missingOrAmbiguousRetrospectiveIndustryAtSignal",d,code,str(len(ind)))
        for raw in quotes:
            code=lift(raw)
            if not any(a<=d and (not b or d<b) for a,b in listing.get(code,())):
                problem(evidence,counts,"quotedCodeOutsideMetadataListingAtSignal",d,raw)

def financial_audit(db,evidence,counts,part,meta):
    listing,_,_=listing_map(meta)
    expected={q.end_time.strftime("%Y%m%d") for q in pd.period_range(part[:4]+"-01",min(part[-4:]+"-12","2026-09"),freq="Q")}
    for ep in sorted(METRICS):
        marks={x[0] for x in db.execute("SELECT query_key FROM source_data WHERE endpoint=?",(ep,))}
        for q in sorted(expected-marks):problem(evidence,counts,"missingFinancialQuarterPartition",q,detail=ep)
        for key,raw,n in db.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint=? ORDER BY query_key",(ep,)):
            arr=json.loads(raw)
            if len(arr)!=n:raise ValueError("financial raw count mismatch")
            groups=defaultdict(list); present_count=set()
            for r in arr:
                rawcode=r.get("ts_code")
                if not board(rawcode):continue
                code=lift(rawcode); counts[ep+"RawRows"]+=1
                reasons=Counter(); item=candidate(ep,r,key,reasons)
                counts.update({ep+"_"+k:v for k,v in reasons.items()})
                if item is None:
                    if reasons.get("invalidOrUnconfirmedDisclosure") or reasons.get("invalidIssuerOrPeriod"):
                        problem(evidence,counts,"invalidFinancialDisclosureOrKey",key,rawcode,ep)
                    continue
                (_,period),(stamp,typ,vals)=item
                groups[code].append((stamp,typ,vals))
                present_count.add(code)
            for code,versions in groups.items():
                for mode in ("earliest","latest"):
                    eligible=[v for v in versions if mode=="latest" or ep=="fina_indicator_vip" or v[1] in ORIGINAL_TYPES]
                    if not eligible:
                        problem(evidence,counts,"noOriginalConsolidatedVersion",key,code,ep)
                        continue
                    selected=(min if mode=="earliest" else max)(v[0] for v in eligible)
                    vals=[v[2] for v in eligible if v[0]==selected]
                    for index,field in enumerate(METRICS[ep]):
                        v=[row[index] for row in vals]
                        if any(x is None for x in v) or len({str(x) for x in v})!=1:
                            problem(evidence,counts,"financialVersionFieldMissingOrConflict",key,code,ep+":"+mode+":"+field)
                counts["issuerReportPeriodsChecked"]+=1
            # This is a diagnostic, not an assumption that each active issuer was
            # required to publish that specific report or was listed for the whole quarter.
            for code,intervals in listing.items():
                if code.endswith(".BJ") and key<"20211115":continue
                if any(a<=key and (not b or key<b) for a,b in intervals) and code not in present_count:
                    problem(evidence,counts,"activeIssuerNoUsableReportAtPeriod",key,code,ep)

def dividend_archive_audit(db,evidence,counts,part):
    start=part[:4]+"0101"; end=min(part[-4:]+"1231",HI)
    expected=set(pd.date_range(start,end).strftime("%Y%m%d"))
    dates={x[0] for x in db.execute("SELECT query_key FROM source_data WHERE endpoint='dividend' AND query_key<=?",(HI,))}
    for d in sorted(expected-dates):problem(evidence,counts,"missingDividendDatePartition",d)
    for d,raw,n in db.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint='dividend' AND query_key<=?",(HI,)):
        arr=json.loads(raw)
        if len(arr)!=n:raise ValueError("dividend archive count mismatch")
        counts["dividendDatePartitions"]+=1
        counts["dividendRows"]+=len(arr)
        if n>=2000:problem(evidence,counts,"dividendPartitionAtProviderCap",d)
        for r in arr:
            c=r.get("ts_code")
            if not c or r.get("ex_date")!=d:
                problem(evidence,counts,"dividendWrongDateOrCode",d,c or "")
                continue
            if r.get("div_proc")=="实施":
                counts["implementedDividendRows"]+=1
                if (not all(present(r.get(k)) for k in ("end_date","record_date","pay_date","imp_ann_date"))
                    or r.get("cash_div_tax") is None or not positive(r.get("base_share"))):
                    problem(evidence,counts,"implementedDividendTermsUnresolved",d,c)

def execution_audit(db,evidence,counts,part):
    official=bulk_query(os.environ["TUSHARE_TOKEN"],"trade_cal",exchange="SSE",
                         start_date=part[:4]+"0101",end_date=min(part[-4:]+"1231",HI),is_open="1",fields="cal_date,is_open")
    expected=set(official.cal_date.astype(str))
    if not expected or len(expected)!=len(official) or len(expected)>=6000:raise ValueError("invalid official exchange calendar")
    for ep in ("stk_limit","suspend_d"):
        seen={x[0] for x in db.execute("SELECT query_key FROM source_data WHERE endpoint=? AND query_key<=?",(ep,HI))}
        for d in sorted(expected-seen):problem(evidence,counts,"missingExecutionCalendarPartition",d,detail=ep)
        for d,raw,n in db.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint=? AND query_key<=?",(ep,HI)):
            rows=json.loads(raw)
            if len(rows)!=n:raise ValueError("execution row count mismatch")
            counts[ep+"Partitions"]+=1;counts[ep+"Rows"]+=n
            keys=set()
            for r in rows:
                c=r.get("ts_code")
                if not board(c):continue
                if r.get("trade_date")!=d:
                    problem(evidence,counts,"executionWrongDateKey",d,c,ep)
                if ep=="stk_limit":
                    if c in keys:problem(evidence,counts,"duplicateRawLimitQuote",d,c)
                    keys.add(c)
                    if not positive(r.get("up_limit")) or not positive(r.get("down_limit")):
                        problem(evidence,counts,"nonpositiveOrMissingLimitNeedsIPOOrRuleCheck",d,c)

def archive(root,kind,part,out):
    path=root/(kind+"-"+part+".sqlite")
    restore(root/(kind+"-"+part+".enc"),path)
    epath=root/"issues.sqlite"; ev=ledger(epath); counts=Counter()
    with sqlite3.connect(path) as db:
        has=db.execute("SELECT 1 FROM sqlite_master WHERE name='failed_partitions'").fetchone()
        counts["hasRetryLedger"]=int(bool(has))
        if has:
            for ep,d,n in db.execute("SELECT endpoint,query_key,attempts FROM failed_partitions"):
                problem(ev,counts,"failedSourcePartition",d,detail=ep+":"+str(n))
        if kind=="market":market_audit(db,ev,counts,part,metadata(root))
        elif kind=="finance":financial_audit(db,ev,counts,part,metadata(root))
        elif kind=="dividend":dividend_archive_audit(db,ev,counts,part)
        elif kind=="execution":execution_audit(db,ev,counts,part)
        else:raise ValueError("unknown kind")
    ev.commit();ev.close();encrypt(epath,out)
    print(json.dumps({"finalSourceArchiveAudit":{"kind":kind,"partition":part,"counts":dict(counts),
        "provenanceCertified":False,"encryptedIssueLedger":True}}),flush=True)

def fingerprints(rows):
    # Compare identical vendor field values from the date and security query
    # axes. Exact duplicates are collapsed; disagreements never become zeros.
    fields=FIELDS["dividend"].split(",")
    def value(k,x):
        if isinstance(x,float) and not math.isfinite(x): return None
        if k in {"cash_div_tax","base_share"} and x is not None:
            return float(x)
        return x
    return {json.dumps({k:value(k,r.get(k)) for k in fields},sort_keys=True,ensure_ascii=False,separators=(",",":")) for r in rows}

def issuer_source(code):
    result=[]; offset=0; seen=set()
    for _ in range(20):
        f=bulk_query(os.environ["TUSHARE_TOKEN"],"dividend",ts_code=code,fields=FIELDS["dividend"],limit=2000,offset=offset)
        if not set(FIELDS["dividend"].split(",")).issubset(f.columns):
            raise ValueError("issuer dividend schema missing")
        if f.empty:return result
        rows=json.loads(f.to_json(orient="records",double_precision=15))
        if any(r.get("ts_code")!=code for r in rows):raise ValueError("issuer query returned a different raw code")
        finger=hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).digest()
        if finger in seen:raise ValueError("issuer pagination repeated")
        seen.add(finger);result.extend(rows);offset+=len(rows)
    raise ValueError("issuer pagination bound")

def dividend_issuer(root,index,total,out):
    meta=metadata(root);_,_,codes=listing_map(meta)
    date_rows=defaultdict(list); bad_date_keys=0
    for part in DIV_PARTS:
        p=root/(part+".sqlite"); restore(root/("dividend-"+part+".enc"),p)
        with sqlite3.connect(p) as db:
            lo=max(part[:4]+"0101",LO);hi=min(part[-4:]+"1231",HI)
            expected=set(pd.date_range(lo,hi).strftime("%Y%m%d"))
            seen=set()
            for day,raw,n in db.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint='dividend' AND query_key BETWEEN ? AND ?",(lo,hi)):
                seen.add(day); rows=json.loads(raw)
                if len(rows)!=n:raise ValueError("dividend archive count mismatch")
                if n>=2000:bad_date_keys+=1
                for r in rows:
                    c=r.get("ts_code")
                    if r.get("ex_date")!=day or not board(c):
                        bad_date_keys+=1; continue
                    date_rows[c].append(r); codes.add(c)
            bad_date_keys+=len(expected-seen)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='failed_partitions'").fetchone():
                bad_date_keys+=1
            else:bad_date_keys+=db.execute("SELECT count(*) FROM failed_partitions WHERE endpoint='dividend' AND query_key BETWEEN ? AND ?",(lo,hi)).fetchone()[0]
        p.unlink()
    todo=[c for c in sorted(codes) if int(hashlib.sha256(c.encode()).hexdigest(),16)%total==index]
    epath=root/"issuer-evidence.sqlite"; ev=ledger(epath); counts=Counter()
    consecutive_errors=0
    for i,code in enumerate(todo,1):
        try:
            raw=issuer_source(code)
            consecutive_errors=0
            selected=[r for r in raw if present(r.get("ex_date")) and LO<=r["ex_date"]<=HI]
            undated=[r for r in raw if r.get("div_proc")=="实施" and not present(r.get("ex_date")) and
                     (not present(r.get("end_date")) or r["end_date"]>=LO[:4]+"0101")]
            dated_f= fingerprints(date_rows[code])
            issuer_f=fingerprints(selected)
            state=("unresolved_implemented_missing_date" if undated else
                   "date_archive_incomplete" if bad_date_keys else
                   "axes_agree" if dated_f==issuer_f else "axes_disagree")
            if state=="axes_disagree":
                counts["issuerOnlyEvents"]+=len(issuer_f-dated_f)
                counts["dateOnlyEvents"]+=len(dated_f-issuer_f)
            counts[state]+=1
            if state=="axes_agree" and not selected:counts["agreeNoObservedEventsAcrossFullWindow"]+=1
            ev.execute("INSERT OR REPLACE INTO evidence VALUES(?,?,?)",
                       (code,state,json.dumps({"issuer":raw,"date":date_rows[code]},ensure_ascii=False)))
        except Exception:
            consecutive_errors+=1;counts["issuerQueryUnresolved"]+=1
            ev.execute("INSERT OR REPLACE INTO evidence VALUES(?,?,?)",(code,"issuer_query_unresolved","{}"))
        ev.commit()
        if i%25==0 or i==len(todo):
            print(json.dumps({"dividendIssuerCrosscheck":{"shard":index,"checked":i,"expected":len(todo),
                     "badDatePartitionOrRowKeys":bad_date_keys,"counts":dict(counts)}}),flush=True)
        if consecutive_errors>=12:
            counts["stoppedAfterRepeatedProviderErrors"]=1
            break
    ev.close();encrypt(epath,out)
    print(json.dumps({"dividendIssuerCrosscheckFinal":{"shard":index,"expected":len(todo),
        "checked":i if todo else 0,"counts":dict(counts),"sameProviderTwoQueryAxesOnly":True,
        "badDatePartitionOrRowKeys":bad_date_keys,"encryptedEvidence":True}}),flush=True)

def provider_pages(ep,params,fields):
    out=[];seen=set();offset=0
    for _ in range(30):
        f=bulk_query(os.environ["TUSHARE_TOKEN"],ep,**params,fields=fields,limit=2000,offset=offset)
        if not set(fields.split(",")).issubset(f.columns):raise ValueError("source schema mismatch")
        if f.empty:return out
        rows=json.loads(f.to_json(orient="records",double_precision=15))
        h=hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).digest()
        if h in seen:raise ValueError("source pagination repeated")
        seen.add(h);out.extend(rows);offset+=len(rows)
    raise ValueError("source pagination bound")

def metadata_audit(root,out):
    snap=metadata(root);counts=Counter();epath=root/"metadata-evidence.sqlite";ev=ledger(epath)
    listing,_,_=listing_map(snap);fresh=defaultdict(set)
    for status in ("L","D","P"):
        try:
            rows=provider_pages("stock_basic",{"list_status":status},"ts_code,list_date,delist_date")
            for r in rows:
                c=r.get("ts_code");a,b=r.get("list_date"),r.get("delist_date")
                if board(c) and present(a) and (not b or present(b)):fresh[lift(c)].add((a,b or ""))
            counts["freshListingStatusQueriesSucceeded"]+=1
            ev.execute("INSERT INTO evidence VALUES(?,?,?)",("listing:"+status,"fetched",json.dumps(rows)))
        except Exception:
            counts["freshListingStatusQueriesFailed"]+=1
    for c in sorted(set(fresh)|set(listing)):
        if fresh.get(c,set())!=listing.get(c,set()):
            problem(ev,counts,"freshVersusFrozenListingIntervalsDiffer",HI,c)
    # Query both published taxonomy vintages. Historical membership availability
    # is measured, not inferred from the taxonomy label or backfilled current industry.
    for src in ("SW2014","SW2021"):
        try:
            rows=provider_pages("index_classify",{"level":"L1","src":src},"index_code,industry_name,src")
            if not rows or any(r.get("src")!=src for r in rows):raise ValueError("taxonomy mismatch")
            counts[src+"L1ClassesFetched"]=len(rows)
            ev.execute("INSERT INTO evidence VALUES(?,?,?)",("taxonomy:"+src,"fetched",json.dumps(rows)))
        except Exception:
            counts[src+"ClassifyQueryFailed"]+=1;continue
        for row in rows:
            c=row["index_code"]
            for flag in ("Y","N"):
                try:
                    members=provider_pages("index_member_all",{"l1_code":c,"is_new":flag},
                                           "l1_code,ts_code,in_date,out_date,is_new")
                    counts[src+"MembershipQueriesSucceeded"]+=1
                    counts[src+"MembershipRows"]+=len(members)
                    for m in members:
                        if m.get("l1_code")!=c or not present(m.get("in_date")) or (m.get("out_date") and not present(m["out_date"])):
                            counts[src+"MembershipRowsWithUnverifiedKeys"]+=1
                    ev.execute("INSERT INTO evidence VALUES(?,?,?)",
                               ("industry:"+src+":"+c+":"+flag,"fetched",json.dumps(members)))
                except Exception:
                    counts[src+"MembershipQueriesFailed"]+=1
            ev.commit()
    ev.commit();ev.close();encrypt(epath,out)
    print(json.dumps({"historicalMetadataSourceAudit":{"counts":dict(counts),
        "historicalIndustryVintagesCertified":False,"encryptedEvidence":True}}),flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("mode",choices=("archive","issuer","metadata"))
    p.add_argument("root",type=Path);p.add_argument("kind_or_index");p.add_argument("part_or_total")
    p.add_argument("output",type=Path);a=p.parse_args()
    if a.mode=="archive":archive(a.root,a.kind_or_index,a.part_or_total,a.output)
    elif a.mode=="issuer":dividend_issuer(a.root,int(a.kind_or_index),int(a.part_or_total),a.output)
    else:metadata_audit(a.root,a.output)
