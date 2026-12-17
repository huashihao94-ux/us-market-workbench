"""Compare direct financial candidate versions against pinned bulk archives, without API calls."""
from collections import Counter, defaultdict
from pathlib import Path
import json, sqlite3, sys
from smallcap_v2_bulk_collect import restore, encrypt
from smallcap_v2_offline_audit import candidate
from smallcap_v2_2024_minimal_research import lift

root=Path(sys.argv[1]); out=Path(sys.argv[2])
counts=Counter(); wanted=defaultdict(dict); existing=defaultdict(set)
def normalized(ep,row,day):
    v=candidate(ep,row,day,Counter())
    if v is None: return None
    (issuer,period),(stamp,typ,values)=v
    return (lift(issuer),ep,day), (stamp.isoformat(),typ,values)
p=root/"direct.sqlite";restore(root/"direct.enc",p)
with sqlite3.connect(p) as db:
    for code,ep,day,status,payload in db.execute("SELECT code,endpoint,period,status,payload FROM evidence"):
        counts["targetReportKeys"]+=1
        counts[status]+=1
        for row in json.loads(payload):
            pair=normalized(ep,row,day)
            if pair and pair[0][0]==lift(code):
                wanted[pair[0]][pair[1]]=row
p.unlink()
assert counts["targetReportKeys"]>0
counts["distinctDirectReportKeys"]=len(wanted)
parts=list(root.glob("finance-*.enc"))
assert len(parts)==5, "all five original archive shards needed"
for arc in sorted(parts):
    p=arc.with_suffix(".sqlite");restore(arc,p)
    with sqlite3.connect(p) as db:
        for ep,day,payload,n in db.execute("SELECT endpoint,query_key,raw,rows FROM source_data"):
            rows=json.loads(payload)
            if len(rows)!=n: raise ValueError("archive row count mismatch")
            for row in rows:
                key=(lift(row.get("ts_code")),ep,day)
                if key not in wanted: continue
                pair=normalized(ep,row,day)
                if pair: existing[key].add(pair[1])
    p.unlink()
    print("compared archive",arc.name,flush=True)
dest=root/"delta.sqlite"
with sqlite3.connect(dest) as db:
    db.execute("CREATE TABLE candidate_delta(code TEXT,endpoint TEXT,period TEXT,disclosure TEXT,type TEXT,classification TEXT,payload TEXT)")
    for key,direct in wanted.items():
        orig=existing[key]; orig_dates={(v[0],v[1]) for v in orig}; any_new=False
        if not orig: counts["targetKeysWithoutAnyPriorValidVersion"]+=1
        for sig,row in direct.items():
            counts["distinctDirectVersionsCompared"]+=1
            if sig in orig:
                counts["exactExistingVersions"]+=1;continue
            classification="sameDateTypeDifferentFields" if sig[:2] in orig_dates else "newDisclosureDateOrType"
            counts[classification]+=1
            any_new=True
            db.execute("INSERT INTO candidate_delta VALUES(?,?,?,?,?,?,?)",(*key,*sig[:2],classification,json.dumps(row,ensure_ascii=False)))
        if any_new: counts["reportKeysWithNonduplicateCandidates"]+=1
    db.execute("CREATE TABLE summary(metric TEXT PRIMARY KEY,value INTEGER)")
    db.executemany("INSERT INTO summary VALUES(?,?)",counts.items())
encrypt(dest,out)
print(json.dumps({"financialDelta":dict(counts),"certifiedOrMerged":False},sort_keys=True),flush=True)
