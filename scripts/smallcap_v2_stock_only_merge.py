"""Recheck exact stock-only repairs against original archives, save encrypted accepted evidence."""
import json,sqlite3,sys
from pathlib import Path
from collections import Counter,defaultdict
import pandas as pd
from smallcap_v2_bulk_collect import restore,encrypt
from smallcap_v2_dividend_repair import identity,certified_kind
root=Path(sys.argv[1]);out=Path(sys.argv[2]);p=root/"terms.sqlite";restore(root/"terms.enc",p)
wanted=defaultdict(list); counts=Counter()
with sqlite3.connect(p) as db:
    for code,day,ident,status,old,new in db.execute("SELECT code,ex_date,identity,status,original,correction FROM evidence"):
        counts["reviewed"]+=1
        if status!="explicit_zero_cash_stock_distribution_candidate":continue
        a,b=json.loads(old),json.loads(new);k=tuple(json.loads(ident))
        if identity(a)!=k or identity(b)!=k or a.get("ts_code")!=code or a.get("ex_date")!=day or not all(k) or certified_kind(b,pd.Timestamp(day).date())!="stock_only":
            counts["invalidCandidate"]+=1;continue
        wanted[(day,code)].append((k,a,b))
counts["candidateRows"]=sum(map(len,wanted.values()));found=defaultdict(list)
parts=list(root.glob("dividend-*.enc"));assert len(parts)==4
for arc in sorted(parts):
    q=arc.with_suffix(".sqlite");restore(arc,q)
    with sqlite3.connect(q) as db:
        for day,raw,n in db.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint='dividend'"):
            rows=json.loads(raw)
            if len(rows)!=n:raise ValueError("row count mismatch")
            for a in rows:
                if (day,a.get("ts_code")) in wanted:found[(day,a["ts_code"])].append(a)
    q.unlink()
dest=root/"accepted.sqlite"
with sqlite3.connect(dest) as db:
    db.execute("CREATE TABLE stock_only(identity TEXT PRIMARY KEY,raw_code TEXT,ex_date TEXT,old TEXT,replacement TEXT)")
    for (day,code),group in wanted.items():
        originals=found[(day,code)]
        for k,a,b in group:
            matches=[r for r in originals if identity(r)==k]
            if len(matches)!=1 or matches[0]!=a:
                counts["archiveIdentityMismatchOrConflict"]+=1;continue
            db.execute("INSERT OR IGNORE INTO stock_only VALUES(?,?,?,?,?)",(json.dumps(k),code,day,json.dumps(a),json.dumps(b)))
    counts["acceptedExactStockOnlyIdentities"]=db.execute("SELECT count(*) FROM stock_only").fetchone()[0]
encrypt(dest,out)
print(json.dumps({"verifiedStockOnlyMerge":dict(counts),"sourceRowsUnchanged":True,"overlayReadyForReplay":True}),flush=True)
