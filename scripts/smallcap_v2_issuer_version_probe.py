"""Bounded issuer-level comparison against existing batch archive (same subscription).
No imputation, do not promote unverified source rows or publish issuer records.
"""
import json,os,sys
from collections import Counter,defaultdict
from pathlib import Path
import pandas as pd
import numpy as np
from smallcap_v2_full_history_research import required,unseal
from smallcap_v2_2024_minimal_research import shard
from smallcap_v2_offline_audit import candidate,METRICS
from smallcap_v2_financials import versions
from smallcap_v2_factors import FIVE
from tushare_data_center import query
LABELS={"income_vip":["NI","REV","TR","COST"],"balancesheet_vip":["ASSET","EQUITY"],"cashflow_vip":["OCF"],"fina_indicator_vip":["EX"]}
def normalized_record(ep,raw):
    z=candidate(ep,raw,str(raw.get("end_date")),Counter())
    if not z:return None
    (code,period),(dt,typ,vals)=z
    date=dt.strftime("%Y%m%d")
    return dict(zip(LABELS[ep],vals),period=period.strftime("%Y%m%d"),ann_date=date,f_ann_date=date,report_type=typ)
def main(root,year,rosters,year_artifact):
    token=os.environ["TUSHARE_TOKEN"]; fin=shard(root,"finance",required(year)["finance"])
    plans={x["execution"][:6]:x for x in unseal(rosters)["plans"]};months={2017:["201701","201706","201712"],2018:["201802","201806","201810"]}[year]
    work=[]
    for r in unseal(year_artifact)["records"]:
        if r["month"] not in months:continue
        p=plans[r["month"]];f=pd.DataFrame(r["ranks"]);w=np.array([p["weights"][k] for k in FIVE]);f=f.assign(score=f.S/6+5/6*(f[FIVE].to_numpy()@w)).sort_values(["score","code"],ascending=[False,True])
        assert set(f.head(20).code)==set(p["codes"])
        for group,row in (("selected",f.iloc[19]),("borderline",f.iloc[20])):
            work.append((r["month"],r["signal"],group,row.code))
    assert len(work)==6
    names={x[-1] for x in work}; batch=defaultdict(list)
    for ep,k,raw in fin.execute("SELECT endpoint,query_key,raw FROM source_data"):
        for x in json.loads(raw):
            code=x.get("ts_code")
            if code in names:
                rec=normalized_record(ep,x)
                if rec:batch[(code,ep)].append(rec)
    direct={};fail=Counter();attempts=0
    for code in sorted(names):
        for ep in sorted(METRICS):
            attempts+=1; fields=["ts_code","ann_date","end_date",*METRICS[ep]]
            if ep!="fina_indicator_vip":fields+=["f_ann_date","report_type"]
            try:
                df=query(token,ep.removesuffix("_vip"),ts_code=code,start_date=f"{year-5}0101",end_date=f"{year}1231",fields=",".join(fields))
                if not set(fields)<=set(df):raise ValueError("required columns missing")
                vals=df.astype(object).where(pd.notna(df),None).to_dict("records")
                direct[(code,ep)]=[v for x in vals if (v:=normalized_record(ep,x))]
            except Exception as exc:
                fail[ep+":"+type(exc).__name__]+=1
    output=[]
    for month,signal,group,code in work:
        totals=Counter(); fields=Counter()
        for ep in sorted(METRICS):
            if (code,ep) not in direct:continue
            for latest in (False,True):
                a,b=[versions(pd.DataFrame(v),signal,latest,ep=="fina_indicator_vip") for v in (batch[(code,ep)],direct[(code,ep)])]
                totals["endpointVersionComparisons"]+=1
                for q in a.keys()|b.keys():
                    for field in set(a.get(q,{}))|set(b.get(q,{})):
                        x=a.get(q,{}).get(field,np.nan);y=b.get(q,{}).get(field,np.nan)
                        if np.isfinite(x) and np.isfinite(y):
                            totals["pairedFiniteFields"]+=1
                            if not np.isclose(x,y,rtol=1e-10,atol=1e-8):
                                totals["differentFiniteValues"]+=1;fields[field]+=1
                        elif np.isfinite(x)!=np.isfinite(y):
                            totals["directOnlyFinite" if np.isfinite(y) else "batchOnlyFinite"]+=1
                            fields[field]+=1
        output.append({"month":month,"group":group,**dict(totals),"affectedFields":dict(fields)})
    out={"year":year,"sampleIssuerMonths":len(work),"uniqueIssuerCount":len(names),"apiRequests":attempts,"successfulResponses":len(direct),"errors":dict(fail),"results":output,
        "scope":"small selected and borderline as-of source comparison; no substitution or proof of author source equivalence"}
    Path(f"issuer-version-probe-{year}.json").write_text(json.dumps(out,allow_nan=False))
    print(json.dumps(out,allow_nan=False),flush=True)
    if not direct:raise RuntimeError("No successful issuer endpoint responses")
if __name__=="__main__":main(Path(sys.argv[1]),int(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]))
