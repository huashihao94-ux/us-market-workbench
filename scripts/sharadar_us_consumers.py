"""Private US consumer data preparation. Research exports are NOT public Pages data.
These queries establish data paths, not completed strategies or formal coverage acceptance.
"""
import sys, os, pathlib, json
import duckdb
from sharadar_private_read import attach,encrypt_output
TABLES={
 "etf":["funds","tickers"],
 "stockpool":["fundamentals","daily","stocks"],
 "factor":["fundamentals","daily","funds"],
 "risk":["stocks","funds"],
}
SQL={
 "etf":"""
 WITH catalog AS (
  SELECT ticker,category,exchange,isdelisted,permaticker
  FROM tickers
  WHERE upper("table") IN ('SFP','FUNDS','SHARADAR/SFP')
  QUALIFY row_number() OVER(PARTITION BY ticker ORDER BY lastupdated DESC NULLS LAST,permaticker)=1
 )
 SELECT f.ticker,CAST(f.date AS DATE) AS session,
  TRY_CAST(f.closeunadj AS DOUBLE) AS raw_close,
  TRY_CAST(f.closeadj AS DOUBLE) AS adjusted_close,
  TRY_CAST(f.volume AS DOUBLE)*TRY_CAST(f.close AS DOUBLE)/NULLIF(TRY_CAST(f.closeunadj AS DOUBLE),0) AS raw_volume,
  TRY_CAST(f.close AS DOUBLE)*TRY_CAST(f.volume AS DOUBLE) AS estimated_turnover,
  c.category,c.exchange,c.isdelisted,c.permaticker
 FROM funds f LEFT JOIN catalog c USING(ticker)
 WHERE TRY_CAST(f.closeunadj AS DOUBLE)>0 AND TRY_CAST(f.closeadj AS DOUBLE)>0
 """,
 "stockpool":"""
 WITH p AS (SELECT ticker,date,closeunadj,closeadj FROM stocks
   QUALIFY row_number() OVER(PARTITION BY ticker ORDER BY date DESC,lastupdated DESC)=1),
 d AS (SELECT ticker,date,marketcap,pe,pb,ps,evebitda,ev FROM daily
   QUALIFY row_number() OVER(PARTITION BY ticker ORDER BY date DESC,lastupdated DESC)=1),
 f AS (SELECT * FROM fundamentals WHERE dimension IN ('ARQ','ART','ARY')
   QUALIFY row_number() OVER(PARTITION BY ticker,dimension ORDER BY date DESC,reportperiod DESC,lastupdated DESC)=1)
 SELECT f.*,p.date AS price_date,p.closeunadj AS raw_price,p.closeadj AS adjusted_price,
  d.date AS valuation_date,d.marketcap AS current_marketcap,d.pe AS current_pe,
  d.pb AS current_pb,d.ps AS current_ps,d.evebitda AS current_evebitda
 FROM f LEFT JOIN p USING(ticker) LEFT JOIN d USING(ticker)
 """,
 "factor":"""
 WITH ends AS (SELECT substr(date,1,7) AS month,max(date) AS signal_date FROM funds
  WHERE ticker='SPY' AND date BETWEEN '1999-12-01' AND '2026-12-11' GROUP BY 1),
 m AS (SELECT d.ticker,e.month,e.signal_date,d.marketcap,d.pe,d.pb,d.ps,d.evebitda
   FROM daily d JOIN ends e ON d.date=e.signal_date),
 q AS (SELECT ticker,date,reportperiod,netinc FROM fundamentals WHERE dimension='ARQ'
   QUALIFY row_number() OVER(PARTITION BY ticker,date ORDER BY reportperiod DESC,lastupdated DESC)=1),
 t AS (SELECT ticker,date,reportperiod,netinc FROM fundamentals WHERE dimension='ART'
   QUALIFY row_number() OVER(PARTITION BY ticker,date ORDER BY reportperiod DESC,lastupdated DESC)=1),
 mq AS (SELECT m.*,q.date AS quarter_filing,q.reportperiod AS quarter_period,q.netinc AS quarter_profit
   FROM m ASOF LEFT JOIN q ON m.ticker=q.ticker AND m.signal_date>=q.date)
 SELECT mq.*,t.date AS ttm_filing,t.reportperiod AS ttm_period,t.netinc AS ttm_profit
 FROM mq ASOF LEFT JOIN t ON mq.ticker=t.ticker AND mq.signal_date>=t.date
 """,
 "risk":"""
 WITH recent AS (SELECT ticker,date,TRY_CAST(close AS DOUBLE) AS p FROM stocks
   WHERE date>='2024-01-01' AND TRY_CAST(close AS DOUBLE)>0),
 moving AS (SELECT ticker,date,p,avg(p) OVER w AS ma200,count(*) OVER w AS n
   FROM recent WINDOW w AS (PARTITION BY ticker ORDER BY date ROWS BETWEEN 199 PRECEDING AND CURRENT ROW)),
 breadth AS (SELECT date,count(*) AS observed_stocks,
   avg(CASE WHEN p>ma200 THEN 1.0 ELSE 0.0 END) AS sample_above_ma200
   FROM moving WHERE n=200 GROUP BY date),
 base AS (SELECT date,
   max(CASE WHEN ticker='SPY' THEN TRY_CAST(closeadj AS DOUBLE) END) AS spy_adj,
   max(CASE WHEN ticker='QQQ' THEN TRY_CAST(closeadj AS DOUBLE) END) AS qqq_adj,
   max(CASE WHEN ticker='BIL' THEN TRY_CAST(closeadj AS DOUBLE) END) AS bil_adj,
   max(CASE WHEN ticker='AGG' THEN TRY_CAST(closeadj AS DOUBLE) END) AS agg_adj
   FROM funds WHERE ticker IN ('SPY','QQQ','BIL','AGG') GROUP BY date)
 SELECT base.*,breadth.observed_stocks,breadth.sample_above_ma200 FROM base LEFT JOIN breadth USING(date)
 """,
}
def main():
    module=sys.argv[1];root=pathlib.Path(sys.argv[2])
    db=duckdb.connect()
    db.execute("SET memory_limit='3GB'")
    db.execute("SET threads=2")
    temp=str(root/"spill").replace("'","''")
    db.execute(f"SET temp_directory='{temp}'")
    for table in TABLES[module]:
        attach(db,root,table)
    output=root/"consumer.parquet"
    dst=str(output).replace("'","''")
    db.execute(f"COPY ({SQL[module]}) TO '{dst}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    db.execute(f"CREATE VIEW result AS SELECT * FROM read_parquet('{dst}')")
    count=db.execute("SELECT count(*) FROM result").fetchone()[0]
    if count<=0:raise RuntimeError("empty consumer result")
    info={"consumer":module,"rows":count,"source":"Sharadar full history snapshot","stage":"private_data_prepared_not_dashboard_verified"}
    if module=="etf":
        info["distinct_fund_codes"],info["first"],info["last"],info["missing_turnover"],info["missing_catalog"]=db.execute("SELECT count(distinct ticker),cast(min(session) AS varchar),cast(max(session) AS varchar),count(*) FILTER (WHERE estimated_turnover IS NULL),count(*) FILTER (WHERE category IS NULL) FROM result").fetchone()
        info["benchmark_count"]=db.execute("SELECT count(distinct ticker) FROM result WHERE ticker IN ('SPY','BIL','AGG')").fetchone()[0]
        if info["benchmark_count"]!=3:raise RuntimeError("missing benchmarks")
    elif module=="stockpool":
        info["symbols"],info["with_prices"],info["with_valuation"]=db.execute("SELECT count(distinct ticker),count(*) FILTER (WHERE raw_price IS NOT NULL),count(*) FILTER (WHERE current_marketcap IS NOT NULL) FROM result").fetchone()
    elif module=="factor":
        info["months"],info["quarter_matches"],info["ttm_matches"],future=db.execute("SELECT count(distinct month),count(quarter_filing),count(ttm_filing),count(*) FILTER (WHERE quarter_filing>signal_date OR ttm_filing>signal_date) FROM result").fetchone()
        if future:raise RuntimeError("future financial data")
        info["partial_month_note"]="December 2026 is incomplete; exclude from monthly selection"
        info["limitation"]="PIT valuation/financial join only; price/identity/liquidity/return/industry verification pending"
    else:
        info["breadth_sessions"]=db.execute("SELECT count(*) FROM result WHERE sample_above_ma200 IS NOT NULL").fetchone()[0]
        info["limitation"]="exploratory all-stock sample breadth, not original risk model or verified historical universe"
    db.close()
    encrypt_output(output,root/"consumer.enc")
    output.unlink()
    print(json.dumps(info,ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except Exception as e:
        print(json.dumps({"state":"failed","error_type":type(e).__name__}),flush=True)
        sys.exit(1)
