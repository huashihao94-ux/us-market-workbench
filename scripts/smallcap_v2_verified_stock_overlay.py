"""Read verified stock-only overlay and match exact canonicalized archived source rows."""
import json,sqlite3
from collections import Counter
from smallcap_v2_bulk_collect import restore
from smallcap_v2_2024_minimal_research import lift
from smallcap_v2_dividend_repair import identity,certified_kind
import pandas as pd
def load_stock_only(root,div):
    enc=root/"stock-only-overlay.enc"
    if not enc.is_file():return set()
    p=root/"stock-only-verified.sqlite";restore(enc,p)
    out=set();counts=Counter()
    with sqlite3.connect(p) as db:
        for raw_id,code,day,orig,replacement in db.execute("SELECT identity,raw_code,ex_date,old,replacement FROM stock_only"):
            a,b=json.loads(orig),json.loads(replacement)
            if tuple(json.loads(raw_id))!=identity(a) or identity(a)!=identity(b) or certified_kind(b,pd.Timestamp(day).date())!="stock_only":
                raise ValueError("unverified stock-only overlay identity")
            k=(lift(code),*identity(a)[1:]);a=dict(a,ts_code=k[0])
            row=div.execute("SELECT raw,rows FROM source_data WHERE endpoint='dividend' AND query_key=?",(day,)).fetchone()
            if row is None:continue
            payload=json.loads(row[0])
            if len(payload)!=row[1]:raise ValueError("dividend source count mismatch")
            matches=[r for r in payload if identity(r)==k]
            if len(matches)==1 and matches[0]==a:out.add(k);counts["acceptedInYearArchive"]+=1
            else:counts["conflictingOrChangedYearArchive"]+=1
    p.unlink();print(json.dumps({"exactStockOnlyOverlay":dict(counts)}),flush=True)
    return out
