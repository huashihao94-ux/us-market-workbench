"""Target only raw-code/date adjustment gaps identified by full archive audit.
Retrieve exact per-issuer factor data, retain authenticated overlay candidates;
never use a different security's factor or write to production data.
"""
from collections import Counter, defaultdict
from pathlib import Path
import json, sqlite3, sys
from smallcap_v2_bulk_collect import restore, encrypt
from smallcap_v2_final_source_audit import provider_pages
from smallcap_v2_warmup import positive
from smallcap_v2_2024_minimal_research import present

def run(root,out):
    missing=defaultdict(set);counts=Counter()
    for arc in sorted(root.glob("market-*.enc")):
        p=arc.with_suffix(".sqlite");restore(arc,p)
        with sqlite3.connect(p) as db:
            for d,c in db.execute("SELECT mark,code FROM issues WHERE kind='quoteWithoutPositiveSameRawCodeFactor'"):
                if present(d) and c:missing[c].add(d)
        p.unlink()
    counts["identifiedRawCodes"]=len(missing)
    counts["identifiedRawCodeDateGaps"]=sum(map(len,missing.values()))
    print(json.dumps({"targetedAdjustmentRepairInventory":dict(counts)}),flush=True)
    dbpath=root/"repair.sqlite"
    with sqlite3.connect(dbpath) as db:
        db.execute("CREATE TABLE repair(code TEXT,trade_date TEXT,adj_factor REAL, PRIMARY KEY(code,trade_date))")
        db.execute("CREATE TABLE unresolved(code TEXT,trade_date TEXT,reason TEXT,PRIMARY KEY(code,trade_date))")
        for i,(c,dates) in enumerate(sorted(missing.items(),key=lambda x:(-len(x[1]),x[0])),1):
            try:
                r=provider_pages("adj_factor",{"ts_code":c,"start_date":min(dates),"end_date":max(dates)},"ts_code,trade_date,adj_factor")
                if any(x.get("ts_code")!=c or not present(x.get("trade_date")) for x in r):
                    raise ValueError("unexpected raw issuer/date key")
                by=defaultdict(set)
                for x in r:
                    if x["trade_date"] in dates and positive(x.get("adj_factor")):
                        by[x["trade_date"]].add(float(x["adj_factor"]))
                for d in sorted(dates):
                    v=by.get(d,set())
                    if len(v)==1:
                        db.execute("INSERT INTO repair VALUES(?,?,?)",(c,d,next(iter(v))))
                        counts["exactRawCodeDateFactorRecovered"]+=1
                    else:
                        reason="direct_source_conflict" if len(v)>1 else "direct_source_no_valid_factor"
                        db.execute("INSERT INTO unresolved VALUES(?,?,?)",(c,d,reason));counts[reason]+=1
            except Exception:
                for d in sorted(dates):db.execute("INSERT INTO unresolved VALUES(?,?,?)",(c,d,"direct_query_unresolved"))
                counts["direct_query_unresolved"]+=len(dates)
            db.commit()
            if i%25==0 or i==len(missing):print(json.dumps({"targetedAdjustmentRepairProgress":{"checkedCodes":i,"counts":dict(counts)}}),flush=True)
    encrypt(dbpath,out)
    print(json.dumps({"targetedAdjustmentRepairFinal":{"counts":dict(counts),"encryptedExactKeyOverlay":True,"productionUntouched":True}}),flush=True)

if __name__=="__main__":run(Path(sys.argv[1]),Path(sys.argv[2]))
