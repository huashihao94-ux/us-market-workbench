"""Two-axis dividend evidence for research-only no-event zeros.
The data vendor is the same; never describe this as independent formal source certification.
"""
from collections import defaultdict
import json,sqlite3
from smallcap_v2_bulk_collect import restore
from smallcap_v2_2024_minimal_research import lift, ALIASES
from smallcap_v2_final_source_audit import listing_map

def certified_codes(root,meta):
    p=root/"dividend-evidence.sqlite";restore(root/"dividend-evidence.enc",p)
    with sqlite3.connect(p) as db:
        coverage=json.loads(db.execute("SELECT payload FROM coverage").fetchone()[0])
        if not coverage["datedAxisHasNoObservedPartitionOrKeyDefect"]:
            print(json.dumps({"dividendCertificate":{"usableCodes":0,"reason":"date_axis_not_verified"}}),flush=True);return set()
        statuses=dict(db.execute("SELECT code,status FROM evidence"))
    _,_,raw=listing_map(meta)
    groups=defaultdict(set)
    for c in set(raw)|set(statuses):groups[lift(c)].add(c)
    for old,new in ALIASES.items():
        if new in groups:groups[new].update((old,new))
    usable={c for c,rs in groups.items() if rs and all(statuses.get(r)=="two_axes_agree" for r in rs)}
    print(json.dumps({"dividendCertificate":{"usableCanonicalCodes":len(usable),"scopeCanonicalCodes":len(groups),
          "legacyRetryLedgerProvenanceUnknown":coverage.get("legacyRetryLedgerProvenanceUnknown"),
          "sameProviderTwoAxesOnly":True,"formal":False}}),flush=True)
    return usable
