"""Read-only aggregate adjustment gaps for the strict 2024 research panel."""
from collections import Counter, defaultdict
import json
import sys
from pathlib import Path


def audit(partitions, positive):
    gaps = defaultdict(set)
    matched = set()
    with_return = set()
    for date, prices, factors in partitions:
        month = date[:6]
        for code, row in prices.items():
            if not (positive(row.get("close")) and positive(row.get("vol"))):
                continue
            key = (month, code)
            if code not in factors:
                gaps[key].add("factor_row_absent")
            elif not positive(factors[code].get("adj_factor")):
                gaps[key].add("factor_row_invalid")
            else:
                if code in matched:
                    with_return.add(key)
                matched.add(code)
    result = Counter()
    for key, causes in gaps.items():
        state = ("has_matched_return" if key in with_return else
                 "no_matched_return" if key[1] in matched else "never_matched")
        result[(state, "+".join(sorted(causes)))] += 1
    return {
        "stockMonthsWithGapIncludingNeverMatched": len(gaps),
        "strictReportedScopeStockMonthsWithGap": sum(key[1] in matched for key in gaps),
        "counts": dict(sorted((state + "/" + cause, n)
                               for (state, cause), n in result.items())),
    }


def partitions(db, keyed):
    stmt = """SELECT p.query_key,p.raw,p.rows,f.raw,f.rows FROM source_data p
              LEFT JOIN source_data f
                ON p.query_key=f.query_key AND f.endpoint='adj_factor'
              WHERE p.endpoint='daily' AND p.query_key BETWEEN '20190901' AND '20241129'
              ORDER BY p.query_key"""
    prev = ""
    for date, p, pn, f, fn in db.execute(stmt):
        if date <= prev or f is None:
            raise ValueError("duplicate or missing adjustment partition")
        yield date, keyed(p, pn, date), keyed(f, fn, date)
        prev = date
    if not prev:
        raise ValueError("no daily partitions")


if __name__ == "__main__":
    from smallcap_v2_2024_minimal_research import keyed, positive, shard
    with shard(Path(sys.argv[1]), "market") as db:
        print(json.dumps({"adjustmentCoverageDiagnostic": audit(partitions(db, keyed), positive)}))
