"""Merge matching stock-only notices into a separate encrypted research overlay."""
from pathlib import Path
import json, sqlite3, sys, re
from collections import Counter,defaultdict
import pandas as pd
from smallcap_v2_bulk_collect import restore,encrypt
from smallcap_v2_dividend_repair import identity,certified_kind

def merge(root):
    counts=Counter()
    groups=defaultdict(list)
    target=root/"combined.sqlite"
    restore(root/"stock-only-overlay.enc",target)
    for i in range(4):
        src=root/f"part{i}.sqlite"
        restore(root/f"accelerated-dividend-{i}"/"evidence.enc",src)
        with sqlite3.connect(src) as db:
            for code,day,ident,status,old,new,url,digest in db.execute("SELECT * FROM repairs"):
                counts["reviewed"]+=1
                a,b=json.loads(old),json.loads(new)
                k=tuple(json.loads(ident))
                if (status!="stock_only" or not all(k) or k!=identity(a) or k!=identity(b)
                    or k[0]!=code or k[3]!=day or k[4]>day
                    or not re.fullmatch(r"https://static\.cninfo\.com\.cn/[^?#]+\.pdf",url,re.I)
                    or not re.fullmatch(r"[0-9a-f]{64}",digest)
                    or certified_kind(b,pd.Timestamp(day).date())!="stock_only"):
                    counts["rejected"]+=1
                    continue
                groups[k].append((code,day,a,b,url,digest))
    with sqlite3.connect(target) as db:
        db.execute("CREATE TABLE notice_provenance(identity TEXT PRIMARY KEY,url TEXT,digest TEXT)")
        existing={tuple(json.loads(r[0])) for r in db.execute("SELECT identity FROM stock_only")}
        counts["baseline"]=len(existing)
        for k,rows in groups.items():
            if len(rows)!=1 or k in existing:
                counts["duplicateOrOverlap"]+=1
                continue
            code,day,a,b,url,digest=rows[0]
            db.execute("INSERT INTO stock_only VALUES(?,?,?,?,?)",(json.dumps(k),code,day,json.dumps(a),json.dumps(b)))
            db.execute("INSERT INTO notice_provenance VALUES(?,?,?)",(json.dumps(k),url,digest))
            counts["newCandidatesForExactArchiveMatch"]+=1
    print(json.dumps({"noticeMerge":dict(counts)}),flush=True)
    if not counts["newCandidatesForExactArchiveMatch"]: raise ValueError("no new verified candidates")
    encrypt(target,root/"updated.enc")
    (root/"updated.enc").replace(root/"stock-only-overlay.enc")
if __name__=="__main__": merge(Path(sys.argv[1]))
