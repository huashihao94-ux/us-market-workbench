"""Private second-stage ETF and factor features from authenticated Sharadar snapshot.
Source definitions: https://sharadar.com/docs/faqs and /docs/tickers.
No licensed data values are printed or pushed to Pages.
Outputs are research inputs, not verified strategy selections or backtests.
"""
import pathlib, sys, json
import duckdb
from sharadar_private_read import attach, encrypt_output

TABLES={"etf":["funds","tickers"],"factor":["stocks","funds","tickers"]}
ETF="""
WITH meta AS (
 SELECT ticker,permaticker,exchange,isdelisted,firstpricedate,lastpricedate
 FROM tickers WHERE lower("table") IN ('funds','sfp','sharadar/sfp') AND category='ETF'
 QUALIFY count(distinct permaticker) OVER(PARTITION BY ticker)=1
 AND row_number() OVER(PARTITION BY ticker ORDER BY lastupdated DESC NULLS LAST)=1
), p AS (
 SELECT ticker, date AS session, try_cast(closeunadj AS DOUBLE) AS raw_close,
 try_cast(closeadj AS DOUBLE) AS adjusted_close, try_cast(close AS DOUBLE) AS split_close,
 try_cast(volume AS DOUBLE) AS split_volume
 FROM funds
)
SELECT p.ticker,m.permaticker,p.session,p.raw_close,p.adjusted_close,
 p.split_volume*p.split_close/nullif(p.raw_close,0) AS raw_volume,
 p.split_close*p.split_volume AS estimated_turnover,
 m.exchange,m.isdelisted,m.firstpricedate,m.lastpricedate
FROM p JOIN meta m USING(ticker)
WHERE p.raw_close>0 AND p.adjusted_close>0 AND p.split_close>0 AND p.split_volume>=0
"""
# Calendar ordinals ensure that missing sessions are not silently bridged by daily returns.
# Metadata exchange and industry are current snapshot fields, explicitly not historical PIT.
FACTOR="""
WITH cal AS (
 SELECT date, row_number() OVER(ORDER BY date) AS sid
 FROM (SELECT DISTINCT date FROM funds WHERE ticker='SPY')
), ends AS (
 SELECT substr(date,1,7) AS month,max(date) AS signal_date,max(sid) AS sid
 FROM cal WHERE date<'2026-12-01' GROUP BY 1
), meta AS (
 SELECT ticker,permaticker,name,exchange,category,famaindustry,isdelisted
 FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
 AND category IN ('Domestic Common Stock','Domestic Common Stock Primary Class')
 QUALIFY count(distinct permaticker) OVER(PARTITION BY ticker)=1
 AND row_number() OVER(PARTITION BY ticker ORDER BY lastupdated DESC NULLS LAST)=1
), prices AS (
 SELECT p.ticker,c.sid,c.date,try_cast(p.closeadj AS DOUBLE) AS adj,
 try_cast(p.close AS DOUBLE)*try_cast(p.volume AS DOUBLE) AS amount
 FROM stocks p JOIN cal c USING(date) JOIN meta m USING(ticker)
 WHERE try_cast(p.closeadj AS DOUBLE)>0 AND try_cast(p.closeunadj AS DOUBLE)>0
), lagged AS (
 SELECT *,lag(sid) OVER w AS prev_sid,lag(adj) OVER w AS prev_adj
 FROM prices WINDOW w AS(PARTITION BY ticker ORDER BY sid)
), returns AS (
 SELECT *,CASE WHEN sid=prev_sid+1 AND prev_adj>0 THEN adj/prev_adj-1 END AS r
 FROM lagged
), rolling AS (
 SELECT ticker,date,sid,adj,
 count(amount) OVER w20 AS n20,
 avg(amount) OVER w20 AS average_dollar_volume20,
 count(r) OVER w252 AS return_count252,
 count(*) FILTER(WHERE abs(r)>5) OVER w252 AS extreme_returns252,
 stddev_samp(r) OVER w252 AS raw_daily_vol252,
 count(*) FILTER(WHERE r=0) OVER w252 AS zero_returns252
 FROM returns WINDOW
 w20 AS(PARTITION BY ticker ORDER BY sid RANGE BETWEEN 19 PRECEDING AND CURRENT ROW),
 w252 AS(PARTITION BY ticker ORDER BY sid RANGE BETWEEN 251 PRECEDING AND CURRENT ROW)
), monthly AS (
 SELECT r.*,e.month,m.permaticker,m.exchange,m.category,m.famaindustry,m.isdelisted,m.name
 FROM rolling r JOIN ends e ON r.sid=e.sid JOIN meta m USING(ticker)
 WHERE e.month>='1998-01'
)
SELECT a.*,
 b.adj AS adj_m12,c.adj AS adj_m1,
 CASE WHEN b.adj>0 AND c.adj>0 THEN c.adj/b.adj-1 END AS momentum_12_1_unchecked
FROM monthly a
LEFT JOIN monthly b ON a.ticker=b.ticker AND strptime(a.month,'%Y-%m')-INTERVAL 12 MONTH=strptime(b.month,'%Y-%m')
LEFT JOIN monthly c ON a.ticker=c.ticker AND strptime(a.month,'%Y-%m')-INTERVAL 1 MONTH=strptime(c.month,'%Y-%m')
WHERE a.month>='1999-12'
"""
def main():
    module=sys.argv[1];root=pathlib.Path(sys.argv[2])
    db=duckdb.connect()
    db.execute("SET memory_limit='3GB'");db.execute("SET threads=2")
    spill=str(root/"spill").replace("'","''")
    db.execute(f"SET temp_directory='{spill}'")
    for table in TABLES[module]:attach(db,root,table)
    out=root/"features.parquet";dest=str(out).replace("'","''")
    sql=ETF if module=="etf" else FACTOR
    db.execute(f"COPY ({sql}) TO '{dest}' (FORMAT PARQUET,COMPRESSION ZSTD)")
    db.execute(f"CREATE VIEW result AS SELECT * FROM read_parquet('{dest}')")
    n,syms=db.execute("SELECT count(*),count(distinct ticker) FROM result").fetchone()
    if not n or not syms:raise RuntimeError("empty dataset")
    result={"module":module,"rows":n,"codes":syms,"stage":"private_feature_preparation_not_strategy_acceptance"}
    if module=="etf":
        bad=db.execute("SELECT count(*) FROM result WHERE raw_volume IS NULL OR estimated_turnover IS NULL OR abs(raw_close*raw_volume-estimated_turnover)>greatest(0.01,abs(estimated_turnover)*1e-10)").fetchone()[0]
        dup=db.execute("SELECT count(*) FROM (SELECT ticker,session FROM result GROUP BY 1,2 HAVING count(*)>1)").fetchone()[0]
        benchmarks=db.execute("SELECT count(distinct ticker) FROM result WHERE ticker IN ('SPY','BIL','AGG')").fetchone()[0]
        if bad or dup or benchmarks!=3:raise RuntimeError("ETF price or identity validation")
        result.update(benchmark_count=benchmarks,invalid_turnover=bad,duplicate_keys=dup,
          active_codes=db.execute("SELECT count(distinct ticker) FROM result WHERE upper(isdelisted) IN ('N','NO')").fetchone()[0],
          first=db.execute("SELECT min(session) FROM result").fetchone()[0],last=db.execute("SELECT max(session) FROM result").fetchone()[0],
          limitation="ETF-only provider scope, guide-specific catalog and exact calendar still require independent matching")
    else:
        dup=db.execute("SELECT count(*) FROM (SELECT ticker,month FROM result GROUP BY 1,2 HAVING count(*)>1)").fetchone()[0]
        if dup:raise RuntimeError("duplicate monthly features")
        result.update(months=db.execute("SELECT count(distinct month) FROM result").fetchone()[0],
          complete_20_sessions=db.execute("SELECT count(*) FROM result WHERE n20=20").fetchone()[0],
          available_volatility_rows=db.execute("SELECT count(*) FROM result WHERE return_count252>=126 AND extreme_returns252=0 AND raw_daily_vol252>0").fetchone()[0],
          available_momentum_endpoints=db.execute("SELECT count(momentum_12_1_unchecked) FROM result").fetchone()[0],
          limitation="snapshot metadata; monthly anomaly, PIT join, NYSE threshold, selection and delisting execution still pending")
    db.close()
    encrypt_output(out,root/"features.enc")
    out.unlink()
    print(json.dumps(result,ensure_ascii=False),flush=True)
if __name__=="__main__":
    try:main()
    except Exception as e:
        print(json.dumps({"state":"failed","error_type":type(e).__name__}),flush=True)
        sys.exit(1)
