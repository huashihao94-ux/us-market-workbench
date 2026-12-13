"""Incremental, resumable historical Tushare collection for the existing stock pool.

One invocation fetches at most --batch-size missing SSE trading days, stores
the original collector's exact daily row schema in SQLite and writes only
NON-PRICE progress metadata.  Do not publish the SQLite file unencrypted.
No rolling 3/5/10-year valuation is published until all dates are complete.
"""
import argparse
import datetime as dt
import json
import os
import time
from pathlib import Path
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from tushare_data_center import board, query, require


def latest_allowed_day():
    now = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    today = now.date() if now.hour >= 18 else now.date() - dt.timedelta(days=1)
    return today.strftime("%Y%m%d")


def get_trade_days(token, start, end):
    result = query(token, "trade_cal", exchange="SSE", start_date=start,
                   end_date=end, is_open="1")
    if "cal_date" not in result.columns:
        raise RuntimeError("trade_cal does not contain cal_date")
    days = sorted(set(str(d) for d in result.cal_date))
    if not days or days[0] < start or days[-1] > end:
        raise RuntimeError("Trade calendar incomplete or outside requested window")
    if len(days) >= 6000:
        raise RuntimeError("Trade calendar reached single-response cap")
    return days


def fetch_one_day(token, day):
    """Match the original scripts/tushare_data_center.py daily SQLite schema."""
    jobs = [
        ("daily", dict(trade_date=day, fields="ts_code,trade_date,close,pre_close,amount")),
        ("daily_basic", dict(trade_date=day, fields="ts_code,total_mv,pe_ttm,pb,dv_ttm")),
        ("adj_factor", dict(trade_date=day, fields="ts_code,adj_factor")),
        ("stock_st", dict(trade_date=day, fields="ts_code,trade_date")),
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs_pending=[pool.submit(query,token,endpoint,**params) for endpoint,params in jobs]
        bars,basic,factor,st=[f.result() for f in jobs_pending]
    require(bars,["ts_code","trade_date","close","pre_close","amount"],
            1000,endpoint="daily",day=day)
    require(basic,["ts_code","total_mv","pe_ttm","pb","dv_ttm"],
            1000,endpoint="daily_basic",day=day)
    require(factor,["ts_code","adj_factor"],
            1000,endpoint="adj_factor",day=day)
    require(st,["ts_code","trade_date"],0,1000,endpoint="stock_st",day=day)
    for endpoint,frame in (("daily",bars),("stock_st",st)):
        if len(frame) and set(frame.trade_date.astype(str)) != {day}:
            raise RuntimeError("Unexpected trade dates from "+endpoint+" for "+day)
    bars = bars[bars.ts_code.map(board).notna()]
    frame = (bars.merge(basic,on="ts_code",how="left",validate="one_to_one")
             .merge(factor,on="ts_code",how="left",validate="one_to_one"))
    if frame.empty or len(frame)<1000:
        raise RuntimeError("Too few tradable A shares on "+day)
    frame["adj_factor"]=pd.to_numeric(frame.adj_factor,errors="coerce")
    valid_factor=frame.adj_factor.notna() & np.isfinite(frame.adj_factor) & (frame.adj_factor>0)
    coverage=float(valid_factor.mean())
    if coverage<.90:
        raise RuntimeError("Adjusted-factor coverage below 90% on "+day+
                           "; usable="+str(int(valid_factor.sum()))+
                           "; total="+str(len(frame)))
    excluded=int((~valid_factor).sum())
    if excluded:
        print("EXCLUDED invalid/missing adjustment factors",day,excluded,
              "of",len(frame),"; no price or factor was imputed",flush=True)
    frame=frame.loc[valid_factor].copy()
    if frame.total_mv.isna().mean()>.02:
        raise RuntimeError("Less than 98% market cap coverage on "+day)
    frame["is_st"]=frame.ts_code.isin(set(st.ts_code))
    frame["adj_close"]=frame.close*frame.adj_factor
    frame["mcap"]=frame.total_mv*10000
    if not np.isfinite(frame.adj_close).all() or (frame.adj_close<=0).any():
        raise RuntimeError("Nonpositive/nonfinite adjusted close on "+day)
    rows=json.loads(frame.to_json(orient="records",double_precision=12))
    if len({r["ts_code"] for r in rows})!=len(rows):
        raise RuntimeError("Duplicate symbol in joined daily rows "+day)
    if not rows or any("adj_close" not in r or "mcap" not in r for r in rows):
        raise RuntimeError("Daily schema incomplete on "+day)
    return rows


def save_status(path, payload):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf-8")
    tmp.replace(path)


def backfill(token, cache, status_file, start, end, batch_size):
    if batch_size<1 or batch_size>6000:
        raise ValueError("batch size must be in [1, 6000]")
    days=get_trade_days(token,start,end)
    db=sqlite3.connect(cache)
    try:
        db.execute("create table if not exists daily (d text primary key, rows text not null)")
        present={d for (d,) in db.execute("SELECT d FROM daily WHERE d>=? AND d<=?",
                                          (start,end))}
        before=len(present.intersection(days))
        missing=[d for d in days if d not in present]
        batch=missing[:batch_size]
        processed=[]
        deadline=time.monotonic()+int(os.getenv('TUSHARE_HISTORY_SECONDS','1800'))
        print(f"Trade calendar={len(days)}, cached={before}, missing={len(missing)}, selected={len(batch)}",flush=True)
        try:
            for day in batch:
                if time.monotonic()>=deadline:break
                rows=fetch_one_day(token,day)
                db.execute("INSERT OR REPLACE INTO daily (d,rows) VALUES (?,?)",
                           (day,json.dumps(rows,ensure_ascii=False,separators=(",",":"),allow_nan=False)))
                db.commit()  # each valid day survives a later failure
                processed.append(day)
                print("COMMITTED trading date",day,"rows",len(rows),flush=True)
        except Exception as exc:
            error_category=type(exc).__name__
            # Include a short, token-redacted diagnostic; no paid rows or quotes.
            # This is a bounded smoke test: actionable failure information
            # is far more useful than exit code 1 or a second archive failure.
            error_hint=str(exc).replace(token,"[REDACTED]")[:300]
            raise
        finally:
            stored={d for (d,) in db.execute("SELECT d FROM daily WHERE d>=? AND d<=?",
                                             (start,end))}
            done=len(stored.intersection(days))
            left=len(days)-done
            safe=dict(
                generatedAt=dt.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
                source="Tushare Pro",historicalStart=start,requestedEnd=end,
                mode="encrypted-sqlite-backfill",state=(
                    "error" if "error_category" in locals() else
                    "complete" if not left else "partial"),
                totalTradeDays=len(days),cachedBefore=before,
                collectedThisRun=len(processed),cachedAfter=done,
                remainingTradeDays=left,lastCollectedDate=processed[-1] if processed else None,
                nextMissingDate=next((d for d in days if d not in stored),None),
                historicalDatabaseBuilt=(left==0),
                safeMetadataOnly=True)
            if "error_category" in locals():
                safe["errorType"]=error_category
                safe["errorAtTradeDate"]=batch[len(processed)] if len(processed)<len(batch) else None
                safe["errorHint"]=error_hint
            save_status(status_file,safe)
            print("BACKFILL_PROGRESS",safe["state"],done,"/",len(days),
                  "remaining",left,flush=True)
            if left==0:
                # Historical completeness is a calendar comparison, not merely
                # existence of one old and one recent date.
                assert all(d in stored for d in days)
        return left==0
    finally:
        db.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--cache",default="private-tushare-cache.sqlite")
    parser.add_argument("--status-file",default="tushare-backfill-status.json")
    parser.add_argument("--start",default="20170101")
    parser.add_argument("--end",default="")
    parser.add_argument("--batch-size",type=int,default=6000)
    args=parser.parse_args()
    token=os.environ.get("TUSHARE_TOKEN","").strip()
    if not token:raise RuntimeError("TUSHARE_TOKEN secret unavailable")
    backfill(token,args.cache,args.status_file,args.start,args.end or latest_allowed_day(),
             args.batch_size)


if __name__=="__main__":
    main()
