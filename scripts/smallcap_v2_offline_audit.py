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

# Tushare cumulative consolidated types: https://tushare.pro/document/2?doc_id=33
# Type 4 is a later comparative restatement, never an original filing.
ORIGINAL_TYPES = {"1", "5"}
ASOF_TYPES = ORIGINAL_TYPES | {"4"}
METRICS = {
    "income_vip": ("n_income_attr_p", "revenue", "total_revenue", "oper_cost"),
    "balancesheet_vip": ("total_assets", "total_hldr_eqy_exc_min_int"),
    "cashflow_vip": ("n_cashflow_act",),
    "fina_indicator_vip": ("extra_item",),
}

def candidate(endpoint, row, key, counts):
    period = date_or_none(row.get("end_date"))
    issuer = row.get("ts_code")
    if not isinstance(issuer, str) or not issuer or not period or period.strftime("%Y%m%d") != str(key):
        counts["invalidIssuerOrPeriod"] += 1
        return None
    extra = endpoint == "fina_indicator_vip"
    typ = "indicator" if extra else str(row.get("report_type", ""))
    counts["type_" + (typ if typ in ASOF_TYPES or extra else "excluded")] += 1
    if not extra and typ not in ASOF_TYPES:
        return None
    ann = date_or_none(row.get("ann_date"))
    actual = ann if extra else date_or_none(row.get("f_ann_date"))
    # Missing actual publication for statements stays unresolved; do not use an estimate.
    effective = max(ann, actual) if ann and actual else None
    if not effective or effective <= period:
        counts["invalidOrUnconfirmedDisclosure"] += 1
        return None
    values = tuple(row.get(f) for f in METRICS[endpoint])
    if all(v is None for v in values):
        counts["emptyMetricRows"] += 1
        return None
    return (issuer, period), (effective, typ, values)

def select(candidates, signal, latest):
    eligible = [v for v in candidates if v[0] < signal and (latest or v[1] != "4")]
    if not eligible:
        return "unavailable", None
    eligible_date = (max if latest else min)(v[0] for v in eligible)
    payloads = {v[2] for v in eligible if v[0] == eligible_date}
    if len(payloads) != 1:
        return "conflictingSameDay", None
    return "available", (eligible_date, next(iter(payloads)))

def check_selection():
    from datetime import date
    orig = (date(2014,4,28), "5", (1,))
    restated = (date(2015,4,28), "4", (2,))
    later = (date(2015,4,28), "1", (3,))
    d0, d1 = date(2015,4,28), date(2015,4,29)
    cases = [
        (select([restated,orig],d0,True), ("available",(orig[0],orig[2]))),
        (select([restated,orig],d1,True), ("available",(restated[0],restated[2]))),
        (select([restated,orig],d1,False), ("available",(orig[0],orig[2]))),
        (select([restated],d1,False), ("unavailable",None)),
        (select([restated,later,orig],d1,True), ("conflictingSameDay",None)),
        (select([orig,orig],d0,False), ("available",(orig[0],orig[2]))),
    ]
    fixture={"ts_code":"000001.SZ","end_date":"20140331","ann_date":"20140429",
             "f_ann_date":"20140428","report_type":"1","n_income_attr_p":1}
    x=candidate("income_vip",fixture,"20140331",Counter())
    cases.extend([
        (x[1][0],date(2014,4,29)),
        (candidate("income_vip",dict(fixture, f_ann_date=None),"20140331",Counter()),None),
        (candidate("income_vip",dict(fixture, report_type="2"),"20140331",Counter()),None),
        (candidate("income_vip",dict(fixture, report_type="6"),"20140331",Counter()),None),
    ])
    for actual, expected in cases:
        if actual != expected:
            raise AssertionError("disclosure selection regression")
    return len(cases)

def point_in_time_audit(conn):
    from collections import defaultdict
    from datetime import date
    signals = (date(2014,6,30), date(2016,6,30), date(2017,6,30))
    rows = {ep:defaultdict(list) for ep in ENDPOINTS}
    reasons = {ep:Counter() for ep in ENDPOINTS}
    for endpoint,key,encoded in conn.execute("SELECT endpoint, query_key, raw FROM source_data"):
        for raw in json.loads(encoded):
            entry = candidate(endpoint, raw, key, reasons[endpoint])
            if entry:
                group, version = entry
                rows[endpoint][group].append(version)
    result = {}
    for endpoint,groups in sorted(rows.items()):
        per_cutoff = {}
        for sig in signals:
            totals = Counter()
            for (_,period), versions in groups.items():
                if period >= sig:
                    continue
                first, fv = select(versions,sig,False)
                last, lv = select(versions,sig,True)
                totals["first_" + first] += 1
                totals["latest_" + last] += 1
                if fv and lv and fv[1] != lv[1]:
                    totals["firstVsLatestChanged"] += 1
                if (fv and fv[0] >= sig) or (lv and lv[0] >= sig):
                    raise AssertionError("future disclosure selected")
            per_cutoff[sig.isoformat()] = dict(totals)
        result[endpoint] = {"normalization":dict(reasons[endpoint]), "cutoffs":per_cutoff}
    return result

def main(root):
    fixtures=check_selection()
    archive=root/"v2-bulk.enc"
    db=root/"audit.sqlite"
    restore(archive,db)
    with sqlite3.connect(f"file:{db}?mode=ro",uri=True) as c:
        print(json.dumps({"offlineFinanceAudit":audit(c),"pitFinanceAudit":point_in_time_audit(c),"pitFixtures":fixtures,"usesTushareRequests":False,
                          "fullV2Verified":False,"scope":"finance-2012-2016"}))

if __name__=="__main__":
    main(Path(sys.argv[1]))
