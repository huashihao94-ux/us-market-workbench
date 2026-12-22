"""Read an existing authenticated Sharadar SFP snapshot into the US ETF engine.

Guide 2026-12-09 §§2–3, 5–7: current listed ETF catalog, actual SPY calendar,
positive total-return adjusted prices, existing 91-day raw-close*volume.
Sharadar supplies verified prices first; Alpaca supplies newer/missing prices
and the independently audited liquidity series. No API request or raw publication.
"""
import argparse
from collections import Counter
from itertools import groupby
import json
from datetime import date, timedelta
import math
from pathlib import Path
import sqlite3

BASE = {"SPY", "BIL", "AGG"}

def matched_prices(db, ticker, rows):
    """Return source-relative prices anchored to a verified common raw close."""
    if not rows:
        return [], "no_source_prices"
    if len({r[0] for r in rows}) != len(rows):
        return [], "duplicate_source_date"
    ids = {r[3] for r in rows}
    if len(ids) != 1 or None in ids or not all(str(r[4]).strip().upper() in {"N","NO","FALSE","0"} for r in rows):
        return [], "identity_not_verified"
    other = {d:(raw,adj) for d,raw,adj in db.execute(
        "SELECT d,close,adj_close FROM daily WHERE t=? AND close>0 AND adj_close>0", (ticker,))}
    overlap = [r for r in rows if r[0] in other]
    if not overlap:
        return [], "no_common_anchor"
    anchor, raw, adj, *_ = overlap[-1]
    raw_other, adj_other = other[anchor]
    if round(float(raw),2) != round(float(raw_other),2):
        return [], "raw_anchor_mismatch"
    if not (math.isfinite(adj) and adj>0 and math.isfinite(adj_other) and adj_other>0):
        return [], "invalid_anchor"
    return [(ticker,d,float(p)/float(adj),anchor) for d,c,p,*_ in rows if math.isfinite(p) and p>0], None

def build(db, grouped, snapshot_id):
    """Atomic replace. A failed required benchmark leaves prior archive intact."""
    stats = Counter()
    used = set()
    source_latest = None
    source_first = None
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS author_sharadar_daily(t TEXT,d TEXT,relative_price REAL NOT NULL,anchor_d TEXT NOT NULL,PRIMARY KEY(t,d))")
        db.execute("DELETE FROM author_sharadar_daily")
        for t, rows in grouped:
            stats["catalogMatches"] += 1
            prices, reason = matched_prices(db,t,rows)
            if reason:
                stats[reason] += 1
                continue
            db.executemany("INSERT INTO author_sharadar_daily VALUES(?,?,?,?)",prices)
            used.add(t)
            stats["primaryRows"] += len(prices)
            source_first = min(source_first or prices[0][1],prices[0][1])
            source_latest = max(source_latest or prices[-1][1],prices[-1][1])
        if not {"SPY","BIL"}.issubset(used):
            raise RuntimeError("Sharadar primary source required benchmark identity not verified")
        report = dict(source="Sharadar SFP (verified price primary); Alpaca SIP fallback and verified raw turnover",
            snapshotArtifactId=str(snapshot_id),sourceFirst=source_first,sourceLatest=source_latest,
            primaryProducts=len(used),primaryRows=stats["primaryRows"],
            catalogMatches=stats["catalogMatches"],benchmarkMatches=sorted(BASE & used),
            rejected={k:v for k,v in stats.items() if k not in {"primaryRows","catalogMatches"}},
            sourceSnapshotOnly=True,rawDataPublished=False)
        db.execute("CREATE TABLE IF NOT EXISTS author_sharadar_meta(key TEXT PRIMARY KEY,value TEXT)")
        db.execute("INSERT OR REPLACE INTO author_sharadar_meta VALUES('report',?)",(json.dumps(report),))
    return report

def integrate(db, parquet, snapshot_id):
    import duckdb
    import pandas as pd
    # Keep the existing current ETF catalog, not the broader fund universe.
    asof=db.execute("SELECT MAX(d) FROM daily WHERE t='SPY' AND adj_close>0").fetchone()[0]
    if not asof: raise RuntimeError("SPY calendar missing")
    cutoff=(date.fromisoformat(asof)-timedelta(days=91)).isoformat()
    cat=pd.DataFrame(db.execute("""SELECT c.t,c.listed FROM catalog c
      LEFT JOIN (SELECT t,AVG(amount) liquidity FROM author_turnover WHERE d>? GROUP BY t) l ON l.t=c.t
      LEFT JOIN author_turnover_checks q ON q.t=c.t
      WHERE c.t IN ('SPY','BIL','AGG') OR (q.day>=? AND l.liquidity>=1000000)""",(cutoff,asof)).fetchall(),columns=["ticker","listed"])
    with duckdb.connect() as source:
        source.execute("SET memory_limit='2GB'")
        source.register("eligible",cat)
        cursor=source.execute("""SELECT p.ticker,CAST(p.session AS VARCHAR),p.raw_close,
          p.adjusted_close,p.permaticker,p.isdelisted FROM read_parquet(?) p
          JOIN eligible e USING(ticker) WHERE p.session>=DATE '1990-01-01'
          AND p.session>=CAST(e.listed AS DATE) AND p.raw_close>0 AND p.adjusted_close>0
          ORDER BY p.ticker,p.session""",[str(parquet)])
        def records():
            while True:
                rows=cursor.fetchmany(10000)
                if not rows: break
                yield from rows
        return build(db,((t,[r[1:] for r in group]) for t,group in groupby(records(),key=lambda r:r[0])),snapshot_id)

def main():
    from sharadar_private_read import restore
    p=argparse.ArgumentParser();p.add_argument("archive",type=Path);p.add_argument("db",type=Path)
    p.add_argument("report",type=Path);p.add_argument("snapshot_id");a=p.parse_args()
    out=a.archive.with_suffix(".parquet")
    try:
        restore(a.archive,out)
        with sqlite3.connect(a.db) as db: report=integrate(db,out,a.snapshot_id)
        a.report.write_text(json.dumps(report,ensure_ascii=False,indent=2))
        print(json.dumps(report,ensure_ascii=False),flush=True)
    finally: out.unlink(missing_ok=True)
if __name__=="__main__":main()
