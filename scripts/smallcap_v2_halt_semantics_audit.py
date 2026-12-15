"""Audit legacy all-day interpretation against retained suspend / resume rows."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys

from smallcap_v2_2014_sina_benchmark import month_groups
from smallcap_v2_jan2014_pilot import partition
from smallcap_v2_warmup import open_shards, positive

INTERVAL = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)\s*[-–—~]\s*([01]?\d|2[0-3]):([0-5]\d)")

def classify(rows):
    finishes = []
    full = resumed = False
    for row in rows:
        kind = str(row.get("suspend_type") or "").strip().upper()
        timing = str(row.get("suspend_timing") or "").strip()
        if kind == "R":
            resumed = True
        elif kind == "S" and not timing:
            full = True
        elif kind == "S":
            m = INTERVAL.fullmatch(timing)
            if not m:
                return "ambiguous"
            h1, m1, h2, m2 = map(int, m.groups())
            start, end = h1*60+m1, h2*60+m2
            if start >= end:
                return "ambiguous"
            finishes.append(end)
        else:
            return "ambiguous"
    if any(x >= 900 for x in finishes):
        return "halt_through_close"
    if full:
        return "same_day_resume" if resumed and not finishes else ("ambiguous" if resumed else "all_day_halt")
    if finishes:
        return "intraday_end_before_close"
    return "same_day_resume" if resumed else "ambiguous"

def fixtures():
    cases = (
        ([{"suspend_type":"S"}],"all_day_halt"),
        ([{"suspend_type":"R"}],"same_day_resume"),
        ([{"suspend_type":"S"},{"suspend_type":"R"}],"same_day_resume"),
        ([{"suspend_type":"S","suspend_timing":"09:30-10:00"}],"intraday_end_before_close"),
        ([{"suspend_type":"S","suspend_timing":"14:31-15:00"}],"halt_through_close"),
        ([{"suspend_type":"S","suspend_timing":"unknown"}],"ambiguous"),
        ([{"suspend_type":"S","suspend_timing":"15:01-14:01"}],"ambiguous"),
        ([{"suspend_type":""}],"ambiguous"),
    )
    for raw, want in cases:
        assert classify(raw) == want
    return len(cases)

def main(root):
    checked=fixtures()
    market=open_shards(root,"market_2014")
    execution=open_shards(root,"execution_2014")
    counts=Counter()
    bymonth=defaultdict(Counter)
    months=month_groups(market)
    firsts={g[0] for g in months}
    for day in (d for group in months for d in group):
        hit=execution.execute("SELECT raw,rows FROM source_data WHERE endpoint='suspend_d' AND query_key=?",(day,)).fetchall()
        if len(hit)!=1:
            raise ValueError("missing or duplicated halt partition")
        raw,n=hit[0]; rows=json.loads(raw)
        if len(rows)!=n or any(x.get("trade_date")!=day or not x.get("ts_code") for x in rows):
            raise ValueError("invalid halt partition metadata")
        bycode=defaultdict(list)
        for row in rows:
            bycode[row["ts_code"]].append(row)
            k=row.get("suspend_type")
            counts["rows_"+(k if k in ("S","R") else "unknown")]+=1
        quotes=partition(market,"daily",day) if bycode else {}
        factors=partition(market,"adj_factor",day) if bycode else {}
        limits=partition(execution,"stk_limit",day) if bycode else {}
        for code, events in bycode.items():
            state=classify(events)
            counts[state]+=1
            if state not in {"same_day_resume","intraday_end_before_close"}:
                continue
            q=quotes.get(code,{})
            close,vol,prev=(q.get(k) for k in ("close","vol","pre_close"))
            band=limits.get(code,{})
            up,down=(band.get(k) for k in ("up_limit","down_limit"))
            factor=factors.get(code,{}).get("adj_factor")
            if not all(positive(v) for v in (close,vol,prev,up,down,factor)) or up<down:
                counts["resume_or_intraday_missing_market_evidence"]+=1
                continue
            if not (close<up-.0049 or close>down+.0049):
                continue
            counts["legacy_block_with_directional_quote_evidence"]+=1
            bymonth[day[:6]][state]+=1
            if day in firsts:
                counts["legacy_block_with_evidence_on_rebalance_session"]+=1
    print(json.dumps({"haltSemanticsAudit2014":{
       "sessions":sum(map(len,months)),"fixtureTests":checked,"scope":"all archived securities; not orders or returns",
       "legacyBlocksAllRecords":True,"counts":dict(counts),
       "potentialByMonth":dict(sorted(bymonth.items()))}}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
