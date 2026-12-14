"""Read the existing authenticated archive, emitting only quality counts."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

from smallcap_v2_bulk_collect import restore

ENDPOINTS = {"income_vip", "balancesheet_vip", "cashflow_vip", "fina_indicator_vip"}

def date_or_none(value):
    if value is None:
        return None
    s=str(value)
    if len(s)!=8 or not s.isdecimal():
        return None
    try:
        return datetime.strptime(s,"%Y%m%d").date()
    except ValueError:
        return None

def audit(conn):
    counts={ep:Counter() for ep in ENDPOINTS}
    for endpoint,key,encoded,count in conn.execute(
        "SELECT endpoint, query_key, raw, rows FROM source_data"):
        if endpoint not in counts:
            raise ValueError("unexpected archive endpoint")
        c=counts[endpoint]
        c["partitions"]+=1
        raw=json.loads(encoded)
        if not isinstance(raw,list) or len(raw)!=count:
            raise ValueError("corrupt archive partition")
        seen=Counter()
        first_seen={}
        for row in raw:
            as_of=date_or_none(row.get("f_ann_date")) or date_or_none(row.get("ann_date"))
            period=date_or_none(row.get("end_date"))
            code=row.get("ts_code")
            c["rows"]+=1
            c["missingPublicationDate"]+=int(not as_of)
            c["wrongReportPeriod"]+=int(not period or period.strftime("%Y%m%d")!=str(key))
            c["publicationNotAfterPeriodEnd"]+=int(bool(as_of and period and as_of<=period))
            if code and period and as_of:
                k=(code, period)
                seen[k]+=1
                if k in first_seen and first_seen[k]!=as_of:
                    c["rowsWithAlternativePublicationDate"]+=1
                first_seen.setdefault(k,as_of)
        c["issuerPeriodsWithMultipleRows"]+=sum(n>1 for n in seen.values())
    return {k:dict(v) for k,v in sorted(counts.items())}

def main(root):
    archive=root/"v2-bulk.enc"
    db=root/"audit.sqlite"
    restore(archive,db)
    with sqlite3.connect(f"file:{db}?mode=ro",uri=True) as c:
        print(json.dumps({"offlineFinanceAudit":audit(c),"usesTushareRequests":False,
                          "fullV2Verified":False,"scope":"finance-2012-2016"}))

if __name__=="__main__":
    main(Path(sys.argv[1]))
