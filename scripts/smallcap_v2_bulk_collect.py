"""Resumable bulk quarterly source acquisition; never publishes licensed raw data.
A completed page walk is a collection milestone, NOT certification of PIT completeness.
Encrypted SQLite archives are separate from the existing stock/ETF database.
"""
import argparse, hashlib, json, os, sqlite3, datetime, zlib
from pathlib import Path
import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from private_history_store import password_key
from tushare_data_center import query

FIELDS={
"income_vip":"ts_code,ann_date,f_ann_date,end_date,report_type,n_income_attr_p,revenue,total_revenue,oper_cost",
"balancesheet_vip":"ts_code,ann_date,f_ann_date,end_date,report_type,total_assets,total_hldr_eqy_exc_min_int",
"cashflow_vip":"ts_code,ann_date,f_ann_date,end_date,report_type,n_cashflow_act",
"fina_indicator_vip":"ts_code,ann_date,end_date,extra_item",
"dividend":"ts_code,end_date,div_proc,cash_div_tax,base_share,base_date,record_date,ex_date,pay_date,imp_ann_date"
}
MAGIC=b"V2BULK1"
def restore(archive,db):
    raw=archive.read_bytes()
    if not raw.startswith(MAGIC): raise ValueError("Invalid archive format")
    p=len(MAGIC); salt=raw[p:p+16]; nonce=raw[p+16:p+28]
    db.write_bytes(zlib.decompress(AESGCM(password_key(salt)).decrypt(nonce,raw[p+28:],MAGIC)))
    with sqlite3.connect(db) as c:
        if c.execute("PRAGMA integrity_check").fetchone()[0]!="ok": raise ValueError("Invalid restored database")
def encrypt(db,archive):
    salt,nonce=os.urandom(16),os.urandom(12)
    raw=zlib.compress(db.read_bytes(),3)
    aes=AESGCM(password_key(salt))
    packed=aes.encrypt(nonce,raw,MAGIC)
    assert aes.decrypt(nonce,packed,MAGIC)==raw
    tmp=archive.with_suffix(".tmp")
    tmp.write_bytes(MAGIC+salt+nonce+packed)
    tmp.replace(archive)

def pagewalk(token,ep,params):
    """Preserve duplicate raw records; detect ignored offset instead of silently truncating."""
    offset=0; pages=[]; seen=set()
    for _ in range(100):
        d=query(token,ep,**params,fields=FIELDS[ep],limit=2000,offset=offset)
        missing=set(FIELDS[ep].split(","))-set(d.columns)
        if missing: raise ValueError("missing columns "+str(sorted(missing)))
        if d.empty: return pd.concat(pages,ignore_index=True) if pages else d
        fingerprint=hashlib.sha256(d.to_json(orient="records",double_precision=15).encode()).hexdigest()
        if fingerprint in seen: raise ValueError("Repeated page: endpoint may ignore offset")
        seen.add(fingerprint)
        if ep.endswith("_vip") and set(d.end_date.astype(str))!={params["period"]}: raise ValueError("Unexpected report period")
        if ep=="dividend" and set(d.ex_date.astype(str))!={params["ex_date"]}: raise ValueError("Unexpected ex date")
        pages.append(d); offset+=len(d)
        # Always request the next page, even if the service uses its own lower cap.
    raise ValueError("Page walk exceeded safe bound")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--root",required=True);p.add_argument("--group",required=True)
    p.add_argument("--start",required=True);p.add_argument("--end",required=True)
    p.add_argument("--mode",choices=["finance","dividend"],default="finance")
    p.add_argument("--max-queries",type=int,default=400)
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
    else:
        dates=[d.strftime("%Y%m%d") for d in pd.date_range(a.start,end)]
        tasks=[("dividend",d,dict(ex_date=d)) for d in reversed(dates)]
    errors=[]; processed=0
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE IF NOT EXISTS source_data(endpoint TEXT, query_key TEXT, raw TEXT, rows INTEGER, codes INTEGER, PRIMARY KEY(endpoint,query_key))")
        for ep,d,params in tasks:
            if c.execute("SELECT 1 FROM source_data WHERE endpoint=? AND query_key=?",(ep,d)).fetchone(): continue
            if processed>=a.max_queries: break
            processed+=1
            try:
                f=pagewalk(token,ep,params)
                if a.mode=="finance" and f.empty: raise ValueError("Empty quarterly data")
                raw=f.to_json(orient="records",force_ascii=False,double_precision=15)
                count=int(f.ts_code.nunique())
                c.execute("INSERT INTO source_data VALUES(?,?,?,?,?)",(ep,d,raw,len(f),count))
                c.commit()
                print("COLLECTED",ep,d,len(f),count,flush=True)
            except Exception as e:
                errors.append(dict(endpoint=ep,date=d,error=str(e).replace(token,"[REDACTED]")[:220]))
                print("FAILED",ep,d,errors[-1]["error"],flush=True)
                if len(errors)>=8:break
        records={(e,d):(r,n) for e,d,r,n in c.execute("SELECT endpoint,query_key,rows,codes FROM source_data")}
    done=[(e,d) for e,d,_ in tasks if (e,d) in records]
    encrypt(db,arc)
    result=dict(group=a.group,mode=a.mode,generatedAt=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        requestedStart=a.start,requestedEnd=a.end,expectedPartitions=len(tasks),collectedPartitions=len(done),
        remainingPartitions=len(tasks)-len(done),rawRows=sum(records[k][0] for k in done),
        byEndpoint={ep:{"partitions":sum(k[0]==ep for k in done),"rows":sum(records[k][0] for k in done if k[0]==ep)} for ep in sorted(set(t[0] for t in tasks))},
        latestCollected=max((d for e,d in done),default=None),errors=errors,fullV2Verified=False,
        state="collected_not_verified" if len(done)==len(tasks) else "partial",
        note="Pagination and raw collection only; original/corrected report versions, listing coverage, financial normalization and V2 selection still require verification.")
    status.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print("BULK_PROGRESS",result["collectedPartitions"],"/",result["expectedPartitions"],flush=True)
if __name__=="__main__":main()
