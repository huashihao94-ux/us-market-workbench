"""Attempt targeted recovery under existing Tushare permissions; encrypted evidence only.
An eligible single-source lead is not a certified repair or authorization to overwrite data.
"""
import os,sys,json,time
from pathlib import Path
from collections import Counter,defaultdict
import numpy as np
import pandas as pd
from smallcap_v2_full_history_research import unseal,seal
from smallcap_v2_2024_minimal_research import ALIASES,lift
from smallcap_v2_bulk_collect import FIELDS
from smallcap_v2_offline_audit import candidate
from smallcap_v2_financials import versions
from tushare_data_center import query

TABLE={"income":"income","balance":"balancesheet","cash":"cashflow","extra":"fina_indicator"}
COLS={"income":["NI","REV","TR","COST"],"balance":["ASSET","EQUITY"],"cash":["OCF"],"extra":["EX"]}
def main(root):
    requested=defaultdict(set)
    for year in (2018,2023):
        for x in unseal(root/f"finance-queue-{year}.enc")["entries"]:
            for g in x["source_requests"]:
                requested[(x["code"],x["signal"],g["table"],g["period"])].add(g["field"])
    count=Counter(); evidence=[]
    token=os.environ["TUSHARE_TOKEN"]
    reverse=defaultdict(list)
    for old,new in ALIASES.items():reverse[new].append(old)
    for (code,signal,table,period),fields in sorted(requested.items()):
        ep=TABLE[table]; rows=[]; fulfilled=set()
        for alias in [code,*reverse[code]]:
            try:
                df=query(token,ep,ts_code=alias,period=period,fields=FIELDS[ep+"_vip"])
                rr=json.loads(df.to_json(orient="records"))
                count["queries_succeeded"]+=1
            except Exception:
                count["query_errors"]+=1;continue
            for raw in rr:
                if lift(raw.get("ts_code"))!=code:continue
                item=candidate(ep+"_vip",raw,period,Counter())
                if item is None:continue
                (issuer,report),(effective,typ,vals)=item
                if effective.strftime("%Y%m%d")>=signal or (table!="extra" and typ not in ("1","5")):continue
                stamp=effective.strftime("%Y%m%d")
                normalized=dict(zip(COLS[table],vals),period=period,ann_date=stamp,f_ann_date=stamp,report_type=typ)
                rows.append({"normalized":normalized,"raw":raw,"source_endpoint":ep,"source_ticker":alias})
        if rows:
            maps=versions(pd.DataFrame([x["normalized"] for x in rows]),signal,latest=False,extra=table=="extra")
            q=pd.Timestamp(period).to_period("Q")
            for field in fields:
                if np.isfinite(maps.get(q,{}).get(field,np.nan)):fulfilled.add(field)
        count["requested_stock_periods"]+=1
        count["requested_fields"]+=len(fields)
        count["field_leads_with_eligible_first_disclosure"]+=len(fulfilled)
        count["unresolved_fields"]+=len(fields-fulfilled)
        count["stock_periods_with_any_lead"]+=bool(fulfilled)
        evidence.append({"code":code,"signal":signal,"table":table,"period":period,"requested":sorted(fields),"eligible_leads":sorted(fulfilled),"source_rows":rows})
        if count["requested_stock_periods"]%20==0:print(json.dumps({"progress":dict(count)}),flush=True)
    seal(Path("targeted-financial-source-evidence.enc"),{"requests":evidence,"scope":"unmerged provider evidence; compare original versions before acceptance"})
    out={"scope":"existing per-issuer API; eligible leads not certified or merged","counts":dict(count)}
    Path("targeted-financial-source-status.json").write_text(json.dumps(out))
    print(json.dumps(out),flush=True)
if __name__=="__main__":main(Path(sys.argv[1]))
