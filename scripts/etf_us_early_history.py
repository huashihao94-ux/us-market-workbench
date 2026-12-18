"""Use the existing authenticated Sharadar fund snapshot for pre-Alpaca prices.
No new source subscriptions; identity and overlap are checked before stitching.
Raw current price/volume and archived Alpaca rows are untouched.
"""
import argparse, json, sqlite3
from collections import Counter
from pathlib import Path
import duckdb
from sharadar_private_read import restore

def earlier(db, parquet):
    import pandas as pd
    # Only current ETF catalog identities with prices prior to the cutoff are considered.
    eligible=db.execute("""SELECT c.t,c.listed,MIN(d.d) FROM catalog c JOIN daily d ON c.t=d.t WHERE c.listed<'2016-01-01' AND d.adj_close>0 GROUP BY c.t,c.listed""").fetchall()
    conn=duckdb.connect()
    lookup=pd.DataFrame(eligible,columns=["ticker","listed","first_alpaca"])
    conn.register("eligible",lookup)
    data=conn.execute("""SELECT p.ticker,CAST(p.session AS VARCHAR) d,p.raw_close,p.adjusted_close,p.permaticker,p.isdelisted,e.listed,e.first_alpaca
      FROM read_parquet(?) p JOIN eligible e ON p.ticker=e.ticker
      WHERE p.session>=DATE '1990-01-01' AND p.session<=CAST(e.first_alpaca AS DATE)
      AND p.session>=CAST(e.listed AS DATE) AND p.adjusted_close>0 AND p.raw_close>0
      ORDER BY p.ticker,p.session""",[str(parquet)]).fetchdf()
    conn.close()
    rows=[];result=Counter();earliest=None;used=set()
    for t,g in data.groupby("ticker"):
        first=g.first_alpaca.iloc[0]
        history=g[g.d<first];anchor=g[g.d==first]
        if history.empty:continue
        if g.d.duplicated().any():
            result["duplicate_source_dates"]+=1;continue
        if g.permaticker.isna().any() or g.permaticker.nunique()!=1 or not all(str(v).strip().upper() in {"N","NO","FALSE","0"} for v in g.isdelisted):
            result["identity_not_verified"]+=1;continue
        a=db.execute("SELECT close,adj_close FROM daily WHERE t=? AND d=?",(t,first)).fetchone()
        if len(anchor)!=1 or not a or a[0] is None or round(float(anchor.raw_close.iloc[0]),2)!=round(float(a[0]),2):
            result["overlap_raw_close_not_matched"]+=1;continue
        scale=float(anchor.adjusted_close.iloc[0])
        if scale<=0:continue
        # Store a price ratio to the verified common anchor. Future adjustments of
        # Alpaca history automatically rescale the earlier series consistently.
        rows.extend((t,d,float(v)/scale,first) for d,v in zip(history.d,history.adjusted_close))
        used.add(t);earliest=min(earliest or history.d.iloc[0],history.d.iloc[0])
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS author_early_daily(t TEXT,d TEXT,relative_price REAL,anchor_d TEXT,PRIMARY KEY(t,d))")
        if rows:db.executemany("INSERT OR REPLACE INTO author_early_daily VALUES(?,?,?,?)",rows)
        db.execute("CREATE TABLE IF NOT EXISTS author_early_meta(key TEXT PRIMARY KEY,value TEXT)")
        report=dict(source="existing Sharadar SFP snapshot",scanStart="1990-01-01",eligible=len(eligible),productsWithEarlierPrice=len(used),earlierRows=len(rows),earliestObserved=earliest,rejections=dict(result),SPYExtended="SPY" in used)
        db.execute("INSERT OR REPLACE INTO author_early_meta VALUES('report',?)",(json.dumps(report),))
    return report

def main():
    p=argparse.ArgumentParser();p.add_argument("archive",type=Path);p.add_argument("db",type=Path);p.add_argument("report",type=Path);a=p.parse_args()
    out=a.archive.with_suffix(".parquet")
    try:
        restore(a.archive,out)
        with sqlite3.connect(a.db) as db:report=earlier(db,out)
        a.report.write_text(json.dumps(report,ensure_ascii=False,indent=2));print(json.dumps(report,ensure_ascii=False))
    finally:out.unlink(missing_ok=True)
if __name__=="__main__":main()
