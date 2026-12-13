"""Join existing encrypted monthly research inputs; no public data output."""
import pathlib,sys,json
import duckdb
from sharadar_private_read import restore,encrypt_output
def main():
 root=pathlib.Path(sys.argv[1]); db=duckdb.connect()
 db.execute("SET memory_limit='3GB'")
 for name in ("financial","features"):
  restore(root/(name+".enc"),root/(name+".parquet"))
  p=str(root/(name+".parquet")).replace("'","''")
  db.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{p}')")
 for name in ("financial","features"):
  if db.execute(f"SELECT count(*) FROM (SELECT ticker,month FROM {name} GROUP BY 1,2 HAVING count(*)>1)").fetchone()[0]:
   raise RuntimeError("ambiguous monthly keys")
 sql="""SELECT p.*,f.marketcap,f.pe,f.pb,f.ps,f.evebitda,f.quarter_filing,f.quarter_period,f.quarter_profit,f.ttm_filing,f.ttm_period,f.ttm_profit
 FROM features p LEFT JOIN financial f ON p.ticker=f.ticker AND p.month=f.month AND p.date=f.signal_date"""
 db.execute("CREATE VIEW joined AS "+sql)
 n,matched,future,months=db.execute("SELECT count(*),count(marketcap),count(*) FILTER (WHERE quarter_filing>date OR ttm_filing>date),count(distinct month) FROM joined").fetchone()
 if future or n!=db.execute("SELECT count(*) FROM features").fetchone()[0]:raise RuntimeError("join integrity")
 out=root/"joined.parquet";p=str(out).replace("'","''")
 db.execute(f"COPY joined TO '{p}' (FORMAT PARQUET, COMPRESSION ZSTD)")
 db.close();encrypt_output(out,root/"joined.enc");out.unlink()
 print(json.dumps({"rows":n,"marketcap_matches":matched,"future_filings":future,"months":months,"stage":"research_join_not_PIT_identity_or_strategy_acceptance"}))
if __name__=="__main__":main()
