"""Target remaining historical industry holes and incomplete dividend terms.
Only dated exact evidence is emitted, in encrypted overlays. Existing data
collection is not repeated and no missing field is invented.
"""
from collections import Counter, defaultdict
from pathlib import Path
import json,sqlite3,sys,time
import pandas as pd
import smallcap_v2_final_source_audit as audit
from smallcap_v2_bulk_collect import restore, encrypt
from smallcap_v2_2024_minimal_research import lift, ALIASES, present
from smallcap_v2_parallel_evidence import issues, finish
from smallcap_v2_dividend_audit import term_failures
from smallcap_v2_dividend_repair import FIELDS, correction, identity
from smallcap_v2_dividend_notice import build_session, verify

# Two other dividend jobs and a financial job use the same token. Reserve
# quota rather than creating rate-limit retries, and query once per issuer.
_original=audit.bulk_query
_last=0.
def paced(*args,**kwargs):
    global _last
    delay=_last-time.monotonic()
    if delay>0:time.sleep(delay)
    _last=time.monotonic()+1.2
    return _original(*args,**kwargs)
audit.bulk_query=paced

def industry(root,out):
    targets=defaultdict(set);counts=Counter()
    for _,d,c,_ in issues(root,"market",["missingOrAmbiguousRetrospectiveIndustryAtSignal"]):
        targets[c].add(d)
    counts["targetIssuerCodes"]=len(targets)
    counts["targetSignalRecords"]=sum(map(len,targets.values()))
    print(json.dumps({"industryIssuerGapInventory":dict(counts)}),flush=True)
    aliases=defaultdict(set)
    for old,new in ALIASES.items():aliases[new].update((old,new))
    p=root/"industry-issuer.sqlite"
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE evidence(code TEXT,signal TEXT,industry TEXT,status TEXT,payload TEXT,PRIMARY KEY(code,signal))")
        for i,(c,days) in enumerate(sorted(targets.items(),key=lambda x:(-sum(d>="20140101" for d in x[1]),-len(x[1]),x[0])),1):
            rows=[];failed=False
            for raw in sorted(aliases.get(c,{c})):
                for flag in ("Y","N"):
                    try:
                        result=audit.provider_pages("index_member_all",{"ts_code":raw,"is_new":flag},
                                  "l1_code,l1_name,ts_code,in_date,out_date,is_new")
                        if any(lift(r.get("ts_code"))!=c for r in result):raise ValueError("wrong issuer")
                        rows.extend(result)
                    except Exception:
                        failed=True;counts["queryFailed"]+=1
            for d in sorted(days):
                members={(r.get("l1_code"),r.get("l1_name")) for r in rows if r.get("l1_code") and present(r.get("in_date")) and
                        r["in_date"]<=d and (not r.get("out_date") or (present(r["out_date"]) and d<r["out_date"]))}
                if failed:state="direct_query_incomplete";value=None
                elif len(members)==1:state="unique_dated_issuer_membership_candidate";value=next(iter(members))[0]
                elif len(members)>1:state="conflicting_dated_membership";value=None
                else:state="no_dated_membership_from_provider";value=None
                counts[state]+=1
                db.execute("INSERT INTO evidence VALUES(?,?,?,?,?)",(c,d,value,state,json.dumps(rows,ensure_ascii=False)))
            db.commit()
            if i%30==0 or i==len(targets):print(json.dumps({"industryIssuerGapProgress":{"checkedCodes":i,"counts":dict(counts)}}),flush=True)
    finish(p,out,counts,"industry_issuer_history")

def terms(root,out):
    targets=defaultdict(set);counts=Counter()
    for _,d,c,_ in issues(root,"dividend",["implementedDividendTermsUnresolved"]):
        targets[d].add(c)
    raw_events=defaultdict(dict)
    for arc in sorted(root.glob("dividend-*.enc")):
        p=arc.with_suffix(".sqlite");restore(arc,p)
        with sqlite3.connect(p) as db:
            for day,cs in sorted(targets.items()):
                result=db.execute("SELECT raw,rows FROM source_data WHERE endpoint='dividend' AND query_key=?",(day,)).fetchone()
                if not result:continue
                rows=json.loads(result[0])
                if len(rows)!=result[1]:raise ValueError("bad source row count")
                for r in rows:
                    c=r.get("ts_code")
                    if c not in cs or r.get("div_proc")!="实施":continue
                    if not term_failures(r,pd.Timestamp(day).date())[0]:continue
                    raw_events[c][json.dumps(r,sort_keys=True,ensure_ascii=False)]=r
        p.unlink()
    counts["targetIssuerCodes"]=len(raw_events)
    counts["targetImplementedRows"]=sum(map(len,raw_events.values()))
    print(json.dumps({"dividendTermRepairInventory":dict(counts)}),flush=True)
    p=root/"dividend-terms.sqlite";session=build_session();cache={};notice_failures=0
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE evidence(code TEXT,ex_date TEXT,identity TEXT,status TEXT,original TEXT,correction TEXT)")
        for i,(c,events) in enumerate(sorted(raw_events.items(),key=lambda x:(-len(x[1]),x[0])),1):
            try:
                direct=audit.provider_pages("dividend",{"ts_code":c},FIELDS)
                if any(r.get("ts_code")!=c for r in direct):raise ValueError("wrong issuer")
            except Exception:
                direct=[];counts["issuerQueriesFailed"]+=1
            for key,old in events.items():
                d=old["ex_date"];stamp=pd.Timestamp(d).date()
                kind,replacement=correction(old,direct,stamp)
                if kind=="cash":state="exact_identity_cash_terms_candidate"
                elif kind=="stock_only":state="explicit_zero_cash_stock_distribution_candidate"
                else:
                    state="unresolved"
                    # Exchange implementation notice can explicitly verify a
                    # stock-only action; never infer zero from missing cash.
                    if notice_failures<6 and all(present(old.get(k)) for k in ("imp_ann_date","record_date","ex_date")):
                        try:
                            verdict=verify(session,cache,old)
                            notice_failures=0
                            if verdict=="stock_only":state="primary_notice_verified_stock_only"
                            else:counts["notice_"+verdict]+=1
                        except Exception:
                            notice_failures+=1;counts["noticeQueryFailed"]+=1
                counts[state]+=1
                db.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?)",(c,d,json.dumps(identity(old)),state,key,json.dumps(replacement,ensure_ascii=False)))
            db.commit()
            if i%25==0 or i==len(raw_events):print(json.dumps({"dividendTermRepairProgress":{"checkedCodes":i,"counts":dict(counts)}}),flush=True)
    session.close();finish(p,out,counts,"dividend_missing_terms")

if __name__=="__main__":
    mode,root,out=sys.argv[1],Path(sys.argv[2]),Path(sys.argv[3])
    {"industry":industry,"terms":terms}[mode](root,out)
