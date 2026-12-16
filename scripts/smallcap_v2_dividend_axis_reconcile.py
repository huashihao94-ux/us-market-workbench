"""Reconcile previously fetched issuer evidence without repeating source requests.
Distinguish excluded securities, verified missing date partitions, and legacy
retry-ledger absence. Never mark a source as independently certified from two
queries to the same vendor.
"""
from collections import Counter, defaultdict
import json, re, sqlite3, sys
from pathlib import Path
import pandas as pd
from smallcap_v2_bulk_collect import restore, encrypt
from smallcap_v2_2024_minimal_research import metadata, present
from smallcap_v2_final_source_audit import (
    LO, HI, DIV_PARTS, board, listing_map, fingerprints)

def index(root, output):
    counts=Counter(); _,_,codes=listing_map(metadata(root))
    dated=defaultdict(list); expected_all=set(pd.date_range(LO,HI).strftime("%Y%m%d")); seen_all=set()
    for part in DIV_PARTS:
        dbpath=root/(part+".sqlite")
        restore(root/("dividend-"+part+".enc"),dbpath)
        with sqlite3.connect(dbpath) as db:
            lo=max(part[:4]+"0101",LO);hi=min(part[-4:]+"1231",HI)
            seen=set()
            for day,raw,n in db.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint='dividend' AND query_key BETWEEN ? AND ?",(lo,hi)):
                if day in seen_all:counts["duplicateDatePartitions"]+=1
                seen_all.add(day); seen.add(day)
                rows=json.loads(raw)
                if len(rows)!=n:raise ValueError("archive row count mismatch")
                if n>=2000:counts["datePartitionsAtOrAboveProviderCap"]+=1
                for r in rows:
                    c=r.get("ts_code")
                    if r.get("ex_date")!=day or not isinstance(c,str) or not re.fullmatch(r"\d{5,6}\.[A-Z]{2,5}",c):
                        counts["invalidDateOrMalformedSecurityKey"]+=1
                        continue
                    if not board(c):
                        counts["excludedNonStrategySecurityRows"]+=1
                        continue
                    dated[c].append(r);codes.add(c)
            expected=set(pd.date_range(lo,hi).strftime("%Y%m%d"))
            counts["missingDatePartitions"]+=len(expected-seen)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='failed_partitions'").fetchone():
                counts["legacyArchivesWithoutRetryLedger"]+=1
            else:
                counts["actualFailedDatePartitions"]+=db.execute("SELECT count(*) FROM failed_partitions WHERE endpoint='dividend' AND query_key BETWEEN ? AND ?",(lo,hi)).fetchone()[0]
        dbpath.unlink()
    counts["expectedDatePartitions"]=len(expected_all)
    counts["observedDatePartitions"]=len(seen_all)
    counts["scopeIssuerRawCodes"]=len(codes)
    actual_blockers=sum(counts[k] for k in ("missingDatePartitions","duplicateDatePartitions","invalidDateOrMalformedSecurityKey","datePartitionsAtOrAboveProviderCap","actualFailedDatePartitions"))
    coverage={"counts":dict(counts),"datedAxisHasNoObservedPartitionOrKeyDefect":actual_blockers==0,
              "legacyRetryLedgerProvenanceUnknown":bool(counts["legacyArchivesWithoutRetryLedger"]),
              "sourceIndependentlyCertified":False}
    p=root/"index.sqlite"
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE coverage(payload TEXT)")
        db.execute("INSERT INTO coverage VALUES(?)",(json.dumps(coverage),))
        db.execute("CREATE TABLE dates(code TEXT PRIMARY KEY, payload TEXT)")
        db.executemany("INSERT INTO dates VALUES(?,?)",((c,json.dumps(dated[c],ensure_ascii=False)) for c in sorted(codes)))
    encrypt(p,output)
    print(json.dumps({"correctedDividendDateCoverage":coverage}),flush=True)

def reconcile(root,output):
    restore(root/"date-index.enc",root/"index.sqlite")
    with sqlite3.connect(root/"index.sqlite") as db:
        coverage=json.loads(db.execute("SELECT payload FROM coverage").fetchone()[0])
        dated={c:json.loads(p) for c,p in db.execute("SELECT code,payload FROM dates")}
    counts=Counter(); checked=set()
    with sqlite3.connect(root/"reconciled.sqlite") as out:
        out.execute("CREATE TABLE coverage(payload TEXT)")
        out.execute("INSERT INTO coverage VALUES(?)",(json.dumps(coverage),))
        out.execute("CREATE TABLE evidence(code TEXT PRIMARY KEY, status TEXT, payload TEXT)")
        for arc in sorted(root.glob("issuer-*.enc")):
            dbpath=arc.with_suffix(".sqlite");restore(arc,dbpath)
            with sqlite3.connect(dbpath) as db:
                for c,old_status,p in db.execute("SELECT code,status,payload FROM evidence"):
                    if c in checked:raise ValueError("duplicate raw security across issuer shards")
                    checked.add(c); raw=json.loads(p)
                    if old_status=="issuer_query_unresolved" or not isinstance(raw.get("issuer"),list):
                        state="issuer_query_unresolved"
                    elif c not in dated:
                        state="issuer_not_in_rebuilt_date_index"
                    else:
                        issuer=raw["issuer"]
                        a=[r for r in issuer if present(r.get("ex_date")) and LO<=r["ex_date"]<=HI]
                        undated=[r for r in issuer if r.get("div_proc")=="实施" and not present(r.get("ex_date")) and
                                (not present(r.get("end_date")) or r["end_date"]>=LO[:4]+"0101")]
                        left=fingerprints(dated[c]); right=fingerprints(a)
                        if undated:state="unresolved_implemented_missing_date"
                        elif not coverage["datedAxisHasNoObservedPartitionOrKeyDefect"]:
                            state="actual_date_partition_or_key_defect"
                        elif left!=right:
                            state="axes_disagree"
                            counts["issuerOnlyEvents"]+=len(right-left)
                            counts["dateOnlyEvents"]+=len(left-right)
                        else:
                            state="two_axes_agree"
                            if not a: counts["agreeNoObservedEventsAcrossFullWindow"]+=1
                        if fingerprints(raw.get("date",[]))!=left:counts["originalVersusRebuiltDatedAxisDiffer"]+=1
                    counts[state]+=1
                    out.execute("INSERT INTO evidence VALUES(?,?,?)",(c,state,p))
            dbpath.unlink()
        counts["checkedRawCodes"]=len(checked)
        counts["notYetCheckedRawCodes"]=len(set(dated)-checked)
        counts["scopeRawCodes"]=len(dated)
    encrypt(root/"reconciled.sqlite",output)
    print(json.dumps({"correctedDividendIssuerEvidence":{"counts":dict(counts),"coverage":coverage,
          "sameProviderTwoQueryAxesOnly":True,"formalDividendSourceCertification":False}}),flush=True)

if __name__=="__main__":
    mode,root,output=sys.argv[1],Path(sys.argv[2]),Path(sys.argv[3])
    if mode=="index":index(root,output)
    elif mode=="reconcile":reconcile(root,output)
    else:raise ValueError("unsupported mode")
