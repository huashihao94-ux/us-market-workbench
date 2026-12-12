"""Collect V2 missing financial inputs in a private, encrypted sample archive.
Checks bulk access and retains raw single-security report versions. No official
portfolio or allocation is published from this diagnostic."""
import os,sys,json,datetime,sqlite3
from pathlib import Path
from tushare_data_center import query
from private_history_store import password_key
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import zlib
import pandas as pd
TOKEN=os.environ["TUSHARE_TOKEN"]
root=Path(sys.argv[1])
root.mkdir(parents=True,exist_ok=True)
db=root/"v2-sources.sqlite"
out=root/"v2-sources.enc"
fields={
"income":"ts_code,ann_date,f_ann_date,end_date,report_type,n_income_attr_p,revenue,total_revenue,oper_cost",
"balancesheet":"ts_code,ann_date,f_ann_date,end_date,report_type,total_assets,total_hldr_eqy_exc_min_int",
"cashflow":"ts_code,ann_date,f_ann_date,end_date,report_type,n_cashflow_act",
"fina_indicator":"ts_code,ann_date,end_date,extra_item",
"dividend":"ts_code,end_date,div_proc,cash_div_tax,base_share,base_date,record_date,ex_date,pay_date,imp_ann_date",
}
report={}
with sqlite3.connect(db) as c:
    c.execute("CREATE TABLE IF NOT EXISTS source_data(endpoint TEXT, query_key TEXT, raw TEXT, PRIMARY KEY(endpoint,query_key))")
    def save(label,ep,params):
        try:
            df=query(TOKEN,ep,**params)
            missing=sorted(set(params["fields"].split(","))-set(df.columns))
            if missing: raise ValueError("missing columns: "+str(missing))
            c.execute("INSERT OR REPLACE INTO source_data VALUES(?,?,?)",(ep,label,df.to_json(orient="records",force_ascii=False,double_precision=15)))
            c.commit()
            stat=dict(ok=bool(len(df)),rows=len(df),uniqueCodes=int(df.ts_code.nunique()) if "ts_code" in df else None)
            if "end_date" in df:
                stat["repeatedCodePeriodRows"]=int(df.duplicated(["ts_code","end_date"]).sum())
            report[label]=stat
            print(label,stat,flush=True)
        except Exception as e:
            report[label]=dict(ok=False,error=str(e).replace(TOKEN,"[REDACTED]")[:200])
    # Actual older price data, including volume; no legacy board filter.
    for day in ["20020104","20050104","20091231","20131231"]:
        for ep,f in [("daily","ts_code,trade_date,close,pre_close,vol"),("daily_basic","ts_code,trade_date,total_mv"),("adj_factor","ts_code,trade_date,adj_factor")]:
            save(day+"_"+ep,ep,dict(trade_date=day,fields=f))
    c.commit()
    # Bulk quarter queries are only a speed/coverage probe; no assumption that
    # VIP returns every original and corrected version or all rows.
    for ep,f in fields.items():
        if ep!="dividend":
            save("bulk_20260930_"+ep,ep+"_vip",dict(period="20260930",fields=f))
        for code in ("000001.SZ","000002.SZ","600519.SH","920002.BJ"):
            params=dict(ts_code=code,fields=f)
            if ep!="dividend": params.update(start_date="20220101",end_date="20261211")
            save(code+"_"+ep,ep,params)
salt,nonce=os.urandom(16),os.urandom(12)
raw=zlib.compress(db.read_bytes())
key=password_key(salt)
cipher=AESGCM(key).encrypt(nonce,raw,b'V2SRC1')
assert AESGCM(key).decrypt(nonce,cipher,b'V2SRC1')==raw
out.write_bytes(b'V2SRC1'+salt+nonce+cipher)
Path("smallcap-v2-source-collection-status.json").write_text(json.dumps(dict(
    generatedAt=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    state="sample_collected",fullV2Verified=False,probes=report,
    note="Encrypted raw source samples only; full market history, security identity, report-version completeness and replay are not yet verified."
),ensure_ascii=False,indent=2))
