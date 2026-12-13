"""Resumable bulk quarterly source acquisition; never publishes licensed raw data.
A completed page walk is a collection milestone, NOT certification of PIT completeness.
Encrypted SQLite archives are separate from the existing stock/ETF database.
"""
import argparse, hashlib, json, os, sqlite3, datetime, zlib, time
from pathlib import Path
import pandas as pd
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from private_history_store import password_key
from tushare_data_center import query

FIELDS={
"income_vip":"ts_code,ann_date,f_ann_date,end_date,report_type,n_income_attr_p,revenue,total_revenue,oper_cost",
"balancesheet_vip":"ts_code,ann_date,f_ann_date,end_date,report_type,total_assets,total_hldr_eqy_exc_min_int",
"cashflow_vip":"ts_code,ann_date,f_ann_date,end_date,report_type,n_cashflow_act",
"fina_indicator_vip":"ts_code,ann_date,end_date,extra_item",
"dividend":"ts_code,end_date,div_proc,cash_div_tax,base_share,base_date,record_date,ex_date,pay_date,imp_ann_date",
"daily":"ts_code,trade_date,close,pre_close,vol,amount",
"daily_basic":"ts_code,trade_date,total_mv",
"adj_factor":"ts_code,trade_date,adj_factor",
"stk_limit":"ts_code,trade_date,up_limit,down_limit",
"suspend_d":"ts_code,trade_date,suspend_timing,suspend_type"
}
MAGIC=b"V2BULK1"
# Compatible with the existing V2BULK1 format, streaming to bound RAM.
CHUNK=1024*1024
HEADER=len(MAGIC)+28
def restore(archive,db):
    tmp=db.with_suffix(".restore.tmp")
    try:
        with archive.open("rb") as src,tmp.open("wb") as dst:
            header=src.read(HEADER)
            if len(header)!=HEADER or not header.startswith(MAGIC): raise ValueError("Invalid archive format")
            p=len(MAGIC); salt=header[p:p+16]; nonce=header[p+16:p+28]
            remaining=archive.stat().st_size-HEADER-16
            if remaining<=0: raise ValueError("Truncated archive")
            src.seek(-16,os.SEEK_END);tag=src.read(16);src.seek(HEADER)
            dec=Cipher(algorithms.AES(password_key(salt)),modes.GCM(nonce,tag)).decryptor()
            dec.authenticate_additional_data(MAGIC)
            unpack=zlib.decompressobj()
            while remaining:
                chunk=src.read(min(CHUNK,remaining))
                if not chunk: raise ValueError("Truncated archive")
                remaining-=len(chunk)
                dst.write(unpack.decompress(dec.update(chunk)))
            dst.write(unpack.decompress(dec.finalize()));dst.write(unpack.flush())
            if not unpack.eof: raise ValueError("Incomplete archive stream")
        with sqlite3.connect(tmp) as c:
            if c.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise ValueError("Invalid restored database")
        tmp.replace(db)
    finally: tmp.unlink(missing_ok=True)
def encrypt(db,archive):
    salt,nonce=os.urandom(16),os.urandom(12)
    key=password_key(salt)
    enc=Cipher(algorithms.AES(key),modes.GCM(nonce)).encryptor()
    enc.authenticate_additional_data(MAGIC)
    pack=zlib.compressobj(3);orig=hashlib.sha256()
    tmp=archive.with_suffix(".tmp")
    try:
        with db.open("rb") as src,tmp.open("wb") as dst:
            dst.write(MAGIC+salt+nonce)
            while chunk:=src.read(CHUNK):
                orig.update(chunk);dst.write(enc.update(pack.compress(chunk)))
            dst.write(enc.update(pack.flush()));dst.write(enc.finalize());dst.write(enc.tag)
        # Authenticate and hash decompressed bytes without holding the archive in RAM.
        with tmp.open("rb") as src:
            src.seek(-16,os.SEEK_END);tag=src.read(16);src.seek(HEADER)
            dec=Cipher(algorithms.AES(key),modes.GCM(nonce,tag)).decryptor()
            dec.authenticate_additional_data(MAGIC)
            unpack=zlib.decompressobj();check=hashlib.sha256()
            remaining=tmp.stat().st_size-HEADER-16
            while remaining:
                chunk=src.read(min(CHUNK,remaining))
                if not chunk: raise ValueError("Truncated archive")
                remaining-=len(chunk);check.update(unpack.decompress(dec.update(chunk)))
            check.update(unpack.decompress(dec.finalize()));check.update(unpack.flush())
            if not unpack.eof or check.digest()!=orig.digest():raise ValueError("Archive roundtrip mismatch")
        tmp.replace(archive)
    finally: tmp.unlink(missing_ok=True)

# Official documented page caps where confirmed. Keep conservative defaults
# for endpoints without a documented cap; always walk to an empty page.
PAGE_LIMIT={"daily":6000,"daily_basic":6000,"stk_limit":5800,"suspend_d":5000}
# Two independent runners, each at most ~120 new calls/min; reserve capacity
# for ETF and other jobs using the same token. Shared query retries also paced.
_next_bulk=0.0
def bulk_query(token,ep,**params):
    global _next_bulk
    now=time.monotonic()
    if _next_bulk>now:time.sleep(_next_bulk-now)
    _next_bulk=time.monotonic()+0.50
    return query(token,ep,**params)

def pagewalk(token,ep,params):
    """Preserve duplicate raw records; detect ignored offset instead of silently truncating."""
    offset=0; pages=[]; seen=set()
    for _ in range(100):
        d=bulk_query(token,ep,**params,fields=FIELDS[ep],limit=PAGE_LIMIT.get(ep,2000),offset=offset)
        missing=set(FIELDS[ep].split(","))-set(d.columns)
        if missing: raise ValueError("missing columns "+str(sorted(missing)))
        if d.empty: return pd.concat(pages,ignore_index=True) if pages else d
        fingerprint=hashlib.sha256(d.to_json(orient="records",double_precision=15).encode()).hexdigest()
        if fingerprint in seen: raise ValueError("Repeated page: endpoint may ignore offset")
        seen.add(fingerprint)
        if ep.endswith("_vip") and set(d.end_date.astype(str))!={params["period"]}: raise ValueError("Unexpected report period")
        if ep=="dividend" and set(d.ex_date.astype(str))!={params["ex_date"]}: raise ValueError("Unexpected ex date")
        if "trade_date" in params and set(d.trade_date.astype(str))!={params["trade_date"]}: raise ValueError("Unexpected trading date")
        pages.append(d); offset+=len(d)
        # Always request the next page, even if the service uses its own lower cap.
    raise ValueError("Page walk exceeded safe bound")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--root",required=True);p.add_argument("--group",required=True)
    p.add_argument("--start",required=True);p.add_argument("--end",required=True)
    p.add_argument("--mode",choices=["finance","dividend","market","execution"],default="finance")
    p.add_argument("--max-queries",type=int,default=400)
    p.add_argument("--max-seconds",type=int,default=2100)
    a=p.parse_args(); root=Path(a.root);root.mkdir(parents=True,exist_ok=True)
    db=root/"v2-bulk.sqlite";arc=root/"v2-bulk.enc";status=Path("smallcap-v2-bulk-"+a.group+".json")
    token=os.environ["TUSHARE_TOKEN"]
    if arc.exists():restore(arc,db)
    today=pd.Timestamp.now(tz="Asia/Shanghai").tz_localize(None).normalize()
    end=min(pd.Timestamp(a.end),today)
    if a.mode=="finance":
        # Last reported natural quarter; future quarters are never requested.
        dates=[q.end_time.strftime("%Y%m%d") for q in pd.period_range(a.start,end,freq="Q") if q.end_time.normalize()<=end]
        tasks=[(ep,d,dict(period=d)) for d in reversed(dates) for ep in FIELDS if ep.endswith("_vip")]
    elif a.mode=="dividend":
        dates=[d.strftime("%Y%m%d") for d in pd.date_range(a.start,end)]
        tasks=[("dividend",d,dict(ex_date=d)) for d in reversed(dates)]
    else:
        start=pd.Timestamp(a.start).strftime("%Y%m%d"); stop=end.strftime("%Y%m%d")
        cal=query(token,"trade_cal",exchange="SSE",start_date=start,end_date=stop,is_open="1",fields="cal_date,is_open")
        dates=sorted(set(cal.cal_date.astype(str)))
        if not dates or len(dates)>=6000 or dates[0]<start or dates[-1]>stop or not (cal.is_open.astype(str)=="1").all(): raise ValueError("Invalid source trading calendar")
        endpoints=("daily","daily_basic","adj_factor") if a.mode=="market" else ("stk_limit","suspend_d")
        tasks=[(ep,d,dict(trade_date=d)) for d in dates for ep in endpoints]
    errors=[]; processed=0; started=time.monotonic(); budget_hit=False
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE IF NOT EXISTS source_data(endpoint TEXT, query_key TEXT, raw TEXT, rows INTEGER, codes INTEGER, PRIMARY KEY(endpoint,query_key))")
        c.execute("CREATE TABLE IF NOT EXISTS failed_partitions(endpoint TEXT, query_key TEXT, attempts INTEGER, PRIMARY KEY(endpoint,query_key))")
        retry_counts={(e,d):n for e,d,n in c.execute("SELECT endpoint,query_key,attempts FROM failed_partitions")}
        # Do not let a persistent source gap starve later historical partitions.
        for ep,d,params in sorted(tasks,key=lambda t:retry_counts.get((t[0],t[1]),0)):
            if c.execute("SELECT 1 FROM source_data WHERE endpoint=? AND query_key=?",(ep,d)).fetchone(): continue
            if processed>=a.max_queries or time.monotonic()-started>=a.max_seconds:
                budget_hit=True;break
            processed+=1
            try:
                f=pagewalk(token,ep,params)
                if a.mode=="finance" and f.empty: raise ValueError("Empty quarterly data")
                if ep in ("daily","daily_basic","adj_factor","stk_limit") and f.empty: raise ValueError("Empty required market data")
                if ep in ("daily","daily_basic","adj_factor") and (f.ts_code.duplicated().any() or len(f)<1000): raise ValueError("Duplicate or insufficient market rows")
                raw=f.to_json(orient="records",force_ascii=False,double_precision=15)
                count=int(f.ts_code.nunique())
                c.execute("INSERT INTO source_data VALUES(?,?,?,?,?)",(ep,d,raw,len(f),count))
                c.execute("DELETE FROM failed_partitions WHERE endpoint=? AND query_key=?",(ep,d))
                c.commit()
                print("COLLECTED",ep,d,len(f),count,flush=True)
            except Exception as e:
                c.execute("INSERT INTO failed_partitions VALUES(?,?,1) ON CONFLICT(endpoint,query_key) DO UPDATE SET attempts=attempts+1",(ep,d))
                c.commit()
                errors.append(dict(endpoint=ep,date=d,error=str(e).replace(token,"[REDACTED]")[:220]))
                print("FAILED",ep,d,errors[-1]["error"],flush=True)
                if len(errors)>=8 or any(x in errors[-1]['error'].lower() for x in ('rate limit','too many requests','每分钟','频次','频率','429')):break
        records={(e,d):(r,n) for e,d,r,n in c.execute("SELECT endpoint,query_key,rows,codes FROM source_data")}
    done=[(e,d) for e,d,_ in tasks if (e,d) in records]
    encrypt(db,arc)
    result=dict(group=a.group,mode=a.mode,generatedAt=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        requestedStart=a.start,requestedEnd=a.end,attemptedThisRun=processed,collectionSeconds=round(time.monotonic()-started,1),budgetHit=budget_hit,expectedPartitions=len(tasks),collectedPartitions=len(done),
        remainingPartitions=len(tasks)-len(done),rawRows=sum(records[k][0] for k in done),
        byEndpoint={ep:{"partitions":sum(k[0]==ep for k in done),"rows":sum(records[k][0] for k in done if k[0]==ep)} for ep in sorted(set(t[0] for t in tasks))},
        latestCollected=max((d for e,d in done),default=None),errors=errors,fullV2Verified=False,
        state="collected_not_verified" if len(done)==len(tasks) else "partial",
        note="Raw source partitions only; empty suspension observations do not certify trading availability. Identity, coverage, historical versions, normalization and V2 replay still require verification.")
    status.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print("BULK_PROGRESS",result["collectedPartitions"],"/",result["expectedPartitions"],flush=True)
if __name__=="__main__":main()
