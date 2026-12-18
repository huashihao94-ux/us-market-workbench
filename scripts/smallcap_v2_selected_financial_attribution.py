"""Focused historical source-version audit on actual selected and near-cutoff names.
No author proprietary data or rule changes; output only aggregate evidence.
"""
import json,sys
from pathlib import Path
from collections import defaultdict,Counter
import pandas as pd
import numpy as np
from smallcap_v2_full_history_research import unseal,required
from smallcap_v2_2024_minimal_research import shard
from smallcap_v2_offline_audit import candidate,METRICS
from smallcap_v2_financials import versions
from smallcap_v2_factors import FIVE,select

def main(root,year,rosters,year_artifact):
    fin=shard(root,"finance",required(year)["finance"])
    plans={x["execution"][:6]:x for x in unseal(rosters)["plans"]}
    records=unseal(year_artifact)["records"]
    months={2017:["201701","201706","201712"],2018:["201802","201806","201810"]}[year]
    selected=[r for r in records if r["month"] in months]
    assert len(selected)==3
    report=[]
    for r in selected:
        p=plans[r["month"]]; sig=pd.Timestamp(r["signal"]); ranks=pd.DataFrame(r["ranks"])
        w=np.array([p["weights"][k] for k in FIVE]);ranked=ranks.assign(score=ranks.S/6+5/6*(ranks[FIVE].to_numpy()@w)).sort_values(["score","code"],ascending=[False,True])
        assert set(ranked.head(20).code)==set(p["codes"])
        names=set(ranked.head(40).code); top=set(p["codes"])
        by=defaultdict(list);c=Counter()
        low=(sig-pd.DateOffset(years=4,months=3)).strftime("%Y%m%d")
        for ep,k,encoded in fin.execute("SELECT endpoint,query_key,raw FROM source_data WHERE query_key>=? AND query_key<?",(low,r["signal"])):
            for raw in json.loads(encoded):
                if raw.get("ts_code") not in names:continue
                c["rawRows"]+=1
                item=candidate(ep,raw,k,c)
                if not item:continue
                (code,period),(effective,typ,vals)=item
                if effective>=sig.date():continue
                label={"income_vip":["NI","REV","TR","COST"],"balancesheet_vip":["ASSET","EQUITY"],"cashflow_vip":["OCF"],"fina_indicator_vip":["EX"]}[ep]
                stamp=effective.strftime("%Y%m%d")
                by[(code,ep)].append(dict(zip(label,vals),period=period.strftime("%Y%m%d"),ann_date=stamp,f_ann_date=stamp,report_type=typ))
        groups={"top20":Counter(),"nearCutoff20":Counter()}
        fields=Counter()
        for (code,ep),rs in by.items():
            dst=groups["top20" if code in top else "nearCutoff20"]
            df=pd.DataFrame(rs); extra=ep=="fina_indicator_vip"
            first=versions(df,r["signal"],False,extra);latest=versions(df,r["signal"],True,extra)
            for q in first.keys()&latest.keys():
                for k in first[q].keys()&latest[q].keys():
                    v,z=first[q][k],latest[q][k]
                    dst["pairedFieldVersions"]+=1
                    if np.isfinite(v) and np.isfinite(z):
                        dst["bothFinite"]+=1
                        if not np.isclose(v,z,rtol=1e-10,atol=1e-8):
                            dst["finiteValueChanges"]+=1
                            fields[k]+=1
                    elif np.isfinite(v)!=np.isfinite(z):dst["finiteVsMissing"]+=1
            dst["issuerEndpointGroups"]+=1
        item={"month":r["month"],"candidateCount":len(ranks),"selectedCount":len(top),
              "selectedRowsVerified":20,"rankBoundaryGap":float(ranked.score.iloc[19]-ranked.score.iloc[20]),
              "rawDisclosureDiagnostics":dict(c),"versionDifferencesByGroup":{k:dict(v) for k,v in groups.items()},
              "changedFinancialFields":dict(fields),
              "limitation":"Compares actual archive early/latest reported values, not author's private vendor or a replacement strategy."}
        report.append(item);print(json.dumps(item,allow_nan=False),flush=True)
    Path(f"selected-financial-{year}.json").write_text(json.dumps(report,allow_nan=False))
if __name__=="__main__":main(Path(sys.argv[1]),int(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]))
