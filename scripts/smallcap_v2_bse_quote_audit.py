"""Verify the candidate BSE replay shard at bounded, dated anchors without data calls."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
import json, re, sys
from smallcap_v2_warmup import open_shards

DAYS=("20231031","20231101","20231130","20231229","20240102","20240131","20240207")
ENDPOINTS=("daily","daily_basic","adj_factor","stk_limit","suspend_d")
def main(root):
    rows=json.loads(Path(__file__).with_name("smallcap_v2_bse_official_codes.json").read_text())["pairs"]
    alias={old+".BJ":new+".BJ" for old,new in rows}
    # BSE 2024 published calendar: Jan 1 closed, Lunar New Year starts Feb 9.
    # https://www.bse.cn/Rest_arrangement/200020259.html
    start, end = date(2023, 10, 31), date(2024, 2, 7)
    sessions = tuple(d.strftime("%Y%m%d") for d in
        (start + timedelta(days=i) for i in range((end-start).days+1))
        if d.weekday()<5 and d != date(2024,1,1))
    assert set(DAYS).issubset(sessions)
    with open_shards(root,"market","execution") as db:
        summary={}
        if len(alias) != len(rows) or len(set(alias.values())) != len(alias) or set(alias) & set(alias.values()):
            raise ValueError("BSE official code mapping is not one-to-one")

        checks=Counter()
        absent=defaultdict(list)
        for day in sessions:
            info={}
            buckets={}
            for ep in ENDPOINTS:
                parts=db.execute("SELECT raw,rows FROM source_data WHERE endpoint=? AND query_key=?",(ep,day)).fetchall()
                if len(parts)!=1:
                    absent[ep].append(day)
                    info[ep]={"partitionCount":len(parts),"status":"unavailable_or_ambiguous"}
                    continue
                raw,n=parts[0]
                data=json.loads(raw)
                if not isinstance(data,list) or len(data)!=n or any(str(x.get("trade_date"))!=day for x in data):
                    raise ValueError("unexpected archive endpoint schema")
                found=defaultdict(set)
                for row in data:
                    code=row.get("ts_code","")
                    if isinstance(code,str) and re.fullmatch(r"\d{6}\.BJ",code):
                        found[alias.get(code,code)].add(code)
                buckets[ep]=found
                info[ep]={"partitionCount":1,"canonicalCodeCount":len(found),
                          "multipleAliasesInPartition":sum(len(s)>1 for s in found.values()),
                          "legacyAliasRows":sum(s in alias for v in found.values() for s in v)}
            if "daily" in buckets and "adj_factor" in buckets:
                d,f=buckets["daily"],buckets["adj_factor"]
                info["quoteWithSameRawCodeAdjustment"]=sum(bool(raws & f.get(code,set())) for code,raws in d.items())
                info["quoteWithoutSameRawCodeAdjustment"]=len(d)-info["quoteWithSameRawCodeAdjustment"]
            # Keep the raw code end-to-end for each market-data join.  An alias
            # only indexes the issuer; it cannot supply another quote or factor.
            required=("daily","daily_basic","adj_factor","stk_limit")
            if all(ep in buckets for ep in required):
                quotes=buckets["daily"]
                unique={}
                rejected=defaultdict(int)
                for code,raws in quotes.items():
                    if any(len(buckets[ep].get(code,()))>1 for ep in required):
                        rejected["ambiguous_alias"]+=1
                        continue
                    if any(not buckets[ep].get(code) for ep in required):
                        rejected["missing_market_input"]+=1
                        continue
                    if any(buckets[ep][code]!=raws for ep in required):
                        rejected["market_alias_mismatch"]+=1
                        continue
                    unique[code]=next(iter(raws))
                events=buckets.get("suspend_d")
                info["pointInTimeCodeJoin"]={
                    "uniqueSameRawCodeMarketBundle":len(unique),
                    "rejectedQuoteCount":sum(rejected.values()),
                    "rejectionReasons":dict(rejected),
                    "marketBundleIntersectsSuspendEvent":None if events is None else len(set(unique)&set(events)),
                    "matchedViaDifferentSuspendAlias":None if events is None else sum(
                        code in events and raw not in events[code] for code,raw in unique.items()),
                    "suspendEventWithoutDailyQuote":None if events is None else len(set(events)-set(quotes)),
                    "suspendObservationIsNotExecutableState":True,
                }
                checks["marketBundles"]+=len(unique)
                checks["rejectedQuotes"]+=sum(rejected.values())
                checks["allFourMarketPartitions"]+=1
                if events is not None:
                    checks["sessionsWithAllFivePartitions"]+=1
                    checks["crossAliasSuspendMatches"]+=info["pointInTimeCodeJoin"]["matchedViaDifferentSuspendAlias"]
            if day in DAYS:
                summary[day]=info
        print(json.dumps({"bseArchiveQuoteGate":{"dateScope":summary,
              "calendarWindow":{"start":"20231031","end":"20240207","expectedSessions":len(sessions),
                                "totals":dict(checks),"absentOrAmbiguousPartitions":dict(absent)},
              "executablePositionsVerified":False,"verifiedHistoricalReplay":False}}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
