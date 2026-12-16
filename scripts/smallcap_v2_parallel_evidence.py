"""Parallel evidence repairs using existing encrypted issue ledgers.
No inference from current industry, no invented factors or report versions.
Outputs are authenticated candidate overlays, never production writes.
"""
from collections import Counter, defaultdict
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import io,json,math,sqlite3,sys,socket
from smallcap_v2_bulk_collect import restore, encrypt, FIELDS
from smallcap_v2_2024_minimal_research import lift, metadata, present
from smallcap_v2_final_source_audit import listing_map, board, provider_pages
from smallcap_v2_offline_audit import candidate, METRICS, ORIGINAL_TYPES
from smallcap_v2_warmup import positive

def issues(root,kind,types):
    for arc in sorted(root.glob("issue-"+kind+"-*.enc")):
        dbpath=arc.with_suffix(".sqlite");restore(arc,dbpath)
        with sqlite3.connect(dbpath) as db:
            marks=",".join("?" for _ in types)
            yield from db.execute(f"SELECT kind,mark,code,detail FROM issues WHERE kind IN ({marks})",tuple(types))
        dbpath.unlink()

def finish(dbpath,out,counts,kind):
    encrypt(dbpath,out)
    print(json.dumps({"parallelTargetedEvidence":{"kind":kind,"counts":dict(counts),"encryptedEvidence":True,"productionUntouched":True}}),flush=True)

def industry(root,out):
    counts=Counter();p=root/"source-metadata.sqlite";restore(root/"source-metadata.enc",p)
    intervals=defaultdict(set)
    with sqlite3.connect(p) as db:
        for key,status,payload in db.execute("SELECT code,status,payload FROM evidence WHERE code LIKE 'industry:%'"):
            _,src,l1,_=key.split(":")
            for r in json.loads(payload):
                c=r.get("ts_code");a,b=r.get("in_date"),r.get("out_date")
                if board(c) and present(a) and (not b or present(b)) and r.get("l1_code")==l1:
                    intervals[src,lift(c)].add((a,b or "",l1))
    dbpath=root/"industry-repair.sqlite"
    with sqlite3.connect(dbpath) as db:
        db.execute("CREATE TABLE evidence(signal TEXT, code TEXT, sw2014 TEXT, sw2021 TEXT, category TEXT, PRIMARY KEY(signal,code))")
        for _,d,c,_ in issues(root,"market",["missingOrAmbiguousRetrospectiveIndustryAtSignal"]):
            prior={src:sorted({l1 for a,b,l1 in intervals[src,c] if a<=d and (not b or d<b)}) for src in ("SW2014","SW2021")}
            a,b=prior["SW2014"],prior["SW2021"]
            # 2021 taxonomy standard and investable industry-index transition
            # are different dates; retain both during that transition instead
            # of silently choosing an assumed author's convention.
            if d<"20210730": state="unique_historical_2014_candidate" if len(a)==1 and d>="20140101" else "unresolved"
            elif d>="20211213": state="unique_historical_2021_candidate" if len(b)==1 else "unresolved"
            else:state="transition_both_agree" if len(a)==1 and a==b else "transition_needs_author_source"
            counts[state]+=1
            db.execute("INSERT OR REPLACE INTO evidence VALUES(?,?,?,?,?)",(d,c,json.dumps(a),json.dumps(b),state))
    finish(dbpath,out,counts,"industry_vintage")

def cap(root,out):
    counts=Counter(); listing,_,_=listing_map(metadata(root)); targets=defaultdict(set)
    for _,d,c,_ in issues(root,"market",["noPositiveCapInThisShardSinceListing"]):
        targets[d].add(c)
    target_codes=set().union(*targets.values()) if targets else set()
    counts["targetSignalKeys"]=sum(map(len,targets.values()))
    last={};dbpath=root/"cap-repair.sqlite"
    with sqlite3.connect(dbpath) as ev:
        ev.execute("CREATE TABLE evidence(signal TEXT,code TEXT,source_date TEXT,raw_code TEXT,cap REAL,category TEXT,PRIMARY KEY(signal,code))")
        for arc in sorted(root.glob("market-*.enc")):
            p=arc.with_suffix(".sqlite");restore(arc,p)
            with sqlite3.connect(p) as db:
                for d,raw,n in db.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint='daily_basic' ORDER BY query_key"):
                    rows=json.loads(raw)
                    if len(rows)!=n:raise ValueError("cap archive count mismatch")
                    candidates={}
                    for r in rows:
                        code=r.get("ts_code")
                        if not code:continue
                        c=lift(code)
                        if c not in target_codes or r.get("trade_date")!=d or not positive(r.get("total_mv")):continue
                        priority=(code!=c,code)
                        if c not in candidates or priority<candidates[c][0]:
                            candidates[c]=(priority,code,float(r["total_mv"])*10000)
                    for c,(_,rawcode,v) in candidates.items():last[c]=(d,rawcode,v)
                    for c in targets.get(d,()):
                        active=[a for a,b in listing.get(c,()) if a<=d and (not b or d<b)]
                        value=last.get(c)
                        if len(active)==1 and value and value[0]>=active[0]:
                            state="prior_positive_cap_recovered";src,rawcode,v=value
                        else:state="no_verified_prior_cap";src,rawcode,v=None,None,None
                        counts[state]+=1
                        ev.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?)",(d,c,src,rawcode,v,state))
            p.unlink()
    finish(dbpath,out,counts,"capitalization")

def financial(root,out):
    counts=Counter(); targets=defaultdict(set); reasons=defaultdict(set)
    for k,d,c,detail in issues(root,"finance",["activeIssuerNoUsableReportAtPeriod","noOriginalConsolidatedVersion","financialVersionFieldMissingOrConflict","invalidFinancialDisclosureOrKey"]):
        ep=detail.split(":")[0]
        if ep in METRICS and board(c):
            targets[c,ep].add(d);reasons[c,ep,d].add(detail)
    counts["targetCodeEndpointQueries"]=len(targets)
    counts["targetCodeEndpointPeriodKeys"]=sum(map(len,targets.values()))
    print(json.dumps({"financialTargetedInventory":dict(counts)}),flush=True)
    dbpath=root/"financial-repair.sqlite"
    with sqlite3.connect(dbpath) as db:
        db.execute("CREATE TABLE evidence(code TEXT,endpoint TEXT,period TEXT,status TEXT,payload TEXT,PRIMARY KEY(code,endpoint,period))")
        # Missing whole reports are highest priority, then individual source
        # field/version ambiguities. One per-issuer endpoint fetch covers all
        # affected quarters rather than one call per missing field.
        ordered=sorted(targets.items(),key=lambda x:(-sum(x[0][1] in reasons[x[0][0],x[0][1],d] for d in x[1]),-len(x[1]),x[0]))
        for i,((c,ep),dates) in enumerate(ordered,1):
            try:
                direct=ep.removesuffix("_vip")
                rows=provider_pages(direct,{"ts_code":c},FIELDS[ep])
                if any(lift(r.get("ts_code"))!=lift(c) for r in rows):raise ValueError("unexpected issuer")
                by=defaultdict(list)
                for r in rows:
                    d=r.get("end_date")
                    if d in dates and r.get("ts_code")==c:by[d].append(r)
                for d in dates:
                    valid=[r for r in by[d] if candidate(ep,r,d,Counter())]
                    if valid:
                        state="direct_usable_report_rows"
                        # Source rows are candidates; version-date conflicts
                        # must still be resolved with actual original filings.
                        counts["directUsableVersionRows"]+=len(valid)
                    else:state="no_direct_usable_report"
                    counts[state]+=1
                    db.execute("INSERT INTO evidence VALUES(?,?,?,?,?)",(c,ep,d,state,json.dumps(by[d],ensure_ascii=False)))
            except Exception:
                counts["direct_query_unresolved"]+=len(dates)
                for d in dates:db.execute("INSERT INTO evidence VALUES(?,?,?,?,?)",(c,ep,d,"direct_query_unresolved","[]"))
            db.commit()
            if i%50==0 or i==len(ordered):
                print(json.dumps({"financialTargetedProgress":{"checkedQueries":i,"counts":dict(counts)}}),flush=True)
    finish(dbpath,out,counts,"financial_versions")

def factor_scope(root,out):
    listing,_,_=listing_map(metadata(root));counts=Counter()
    dbpath=root/"scope.sqlite"
    with sqlite3.connect(dbpath) as ev:
        ev.execute("CREATE TABLE evidence(code TEXT,mark TEXT,category TEXT,PRIMARY KEY(code,mark))")
        for arc in sorted(root.glob("issue-market-*.enc")):
            shard=arc.name.removeprefix("issue-market-").removesuffix(".enc")
            p=root/"issues.sqlite";restore(arc,p);m=root/"market.sqlite";restore(root/("market-"+shard+".enc"),m)
            with sqlite3.connect(p) as issues_db, sqlite3.connect(m) as market:
                last_day=None; prices_all={}; factors_all={}
                for d,c in issues_db.execute("SELECT mark,code FROM issues WHERE kind='quoteWithoutPositiveSameRawCodeFactor' ORDER BY mark"):
                    if d!=last_day:
                        p_raw=market.execute("SELECT raw FROM source_data WHERE endpoint='daily' AND query_key=?",(d,)).fetchone()
                        a_raw=market.execute("SELECT raw FROM source_data WHERE endpoint='adj_factor' AND query_key=?",(d,)).fetchone()
                        prices_all=defaultdict(set);factors_all=defaultdict(set)
                        if p_raw and a_raw:
                            for r in json.loads(p_raw[0]):
                                if positive(r.get("close")) and positive(r.get("vol")):prices_all[lift(r["ts_code"])].add(r["ts_code"])
                            for r in json.loads(a_raw[0]):
                                if positive(r.get("adj_factor")):factors_all[lift(r["ts_code"])].add(r["ts_code"])
                        last_day=d
                    k=lift(c); active=[a for a,b in listing.get(k,()) if a<=d and (not b or d<b)]
                    if not active:state="outside_verified_listing_interval"
                    elif len(active)!=1:state="ambiguous_listing_interval"
                    else:
                        if not p_raw or not a_raw:state="missing_partition"
                        else:state="same_security_already_has_valid_raw_pair" if prices_all[k]&factors_all[k] else "eligible_gap_requires_alternative"
                    counts[state]+=1
                    ev.execute("INSERT INTO evidence VALUES(?,?,?)",(c,d,state))
            p.unlink();m.unlink()
    finish(dbpath,out,counts,"factor_eligibility")
def alternative_factor(root,out):
    import baostock as bs
    import socket
    scope=root/"scope.sqlite"
    if not scope.exists():restore(root/"scope.enc",scope)
    targets=defaultdict(set)
    with sqlite3.connect(scope) as db:
        for c,d in db.execute("SELECT code,mark FROM evidence WHERE category='eligible_gap_requires_alternative'"):
            targets[c].add(d)
    counts=Counter();counts["eligibleTargetCodes"]=len(targets)
    counts["eligibleTargetRows"]=sum(map(len,targets.values()))
    dbpath=root/"alternative.sqlite"; socket.setdefaulttimeout(8)
    with sqlite3.connect(dbpath) as db:
        db.execute("CREATE TABLE evidence(code TEXT PRIMARY KEY, payload TEXT, status TEXT)")
        try:
            with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()): login=bs.login()
            ok=login is not None and login.error_code=="0"
        except Exception:ok=False
        if not ok:counts["alternativeLoginFailed"]=1
        for c,dates in sorted(targets.items()):
            if not ok:break
            num,exchange=c.split(".")
            if exchange not in {"SH","SZ"}:
                counts["alternativeDoesNotCoverExchange"]+=len(dates);continue
            fmt=lambda d:d[:4]+"-"+d[4:6]+"-"+d[6:]
            try:
                with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
                    query=bs.query_adjust_factor(code=exchange.lower()+"."+num,start_date=fmt(min(dates)),end_date=fmt(max(dates)))
                    if query.error_code!="0":raise ValueError("query error")
                    rows=[]
                    while query.next():rows.append(dict(zip(query.fields,query.get_row_data())))
                state="alternative_factor_events_found" if rows else "alternative_no_events"
                counts[state]+=1
                db.execute("INSERT INTO evidence VALUES(?,?,?)",(c,json.dumps(rows),state))
            except Exception:
                counts["alternative_query_unresolved"]+=1
        if ok:
            with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):bs.logout()
    finish(dbpath,out,counts,"alternative_qualification_only")

if __name__=="__main__":
    mode,root,out=sys.argv[1],Path(sys.argv[2]),Path(sys.argv[3])
    {"industry":industry,"cap":cap,"finance":financial,"factor-scope":factor_scope,"alternative-factor":alternative_factor}[mode](root,out)
