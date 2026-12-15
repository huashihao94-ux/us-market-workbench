"""Check whether existing dated listing/industry metadata can support BSE replay."""
from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path
import re
import sys
from smallcap_v2_warmup import listing_payload
from smallcap_v2_offline_audit import date_or_none

OPEN = date(2021, 11, 15)
SIGNALS = (date(2021, 11, 12), date(2021, 11, 15), date(2021, 11, 30),
           date(2023, 10, 31), date(2023, 11, 30), date(2023, 12, 29), date(2024, 1, 31))

def listing_audit(rows):
    symbols = defaultdict(set)
    prefixes = Counter()
    for row in rows:
        code = row.get("ts_code") or ""
        if not re.fullmatch(r"\d{6}\.BJ",code):
            continue
        start = date_or_none(row.get("list_date"))
        end = date_or_none(row.get("delist_date"))
        if start and (not row.get("delist_date") or (end and end>=start)):
            symbols[code].add((start,end))
    for k in symbols:
        prefixes[k[:2]]+=1
    data={}
    for s in SIGNALS:
        active=Counter()
        if s>=OPEN:
            for code, spans in symbols.items():
                holds=[a for a,e in spans if a<=s and (not e or s<e)]
                if holds:
                    active["unique" if len(holds)==1 else "ambiguous"]+=1
                    if min(holds)<OPEN:
                        active["earliestDateBeforeBSE"]+=1
        data[str(s)]=dict(active)
    return {"totalBSECodedNames":len(symbols),"prefixCounts":dict(prefixes),"datedRawListingScope":data,
            "earliestDatesNotProvenBSEAdmission":True,"unifiedIdentityNotYetVerified":True}

def main(path):
    rows=listing_payload(Path(path))
    check=listing_audit([{"ts_code":"830111.BJ","list_date":"20200101"},{"ts_code":"830222.BJ","list_date":"20211116"}])
    assert check["datedRawListingScope"]["2021-11-12"]=={}
    assert check["datedRawListingScope"]["2021-11-15"]["unique"]==1
    assert check["datedRawListingScope"]["2021-11-30"]["unique"]==2
    print(json.dumps({"bseExistingListingEvidence":listing_audit(rows)}),flush=True)

if __name__=="__main__":
    main(sys.argv[1])
