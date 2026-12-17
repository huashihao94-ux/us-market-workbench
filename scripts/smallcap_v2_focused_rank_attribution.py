"""Direct attribution of repaired versus original ranks and IC, no new data or strategy changes."""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
from smallcap_v2_full_history_research import unseal
from smallcap_v2_factors import FIVE,dynamic_weights,select

def history(folder,overlay=None):
    rs=[]
    for y in range(2013,2027):
        p=folder/f"year-{y}.enc"
        if overlay and (overlay/p.name).exists():p=overlay/p.name
        rs.extend(unseal(p)["records"])
    return rs

def plans(rs):
    ic=pd.DataFrame(columns=FIVE,dtype=float);out={}
    for x in rs:
        m=pd.Period(x["month"][:4]+"-"+x["month"][4:],freq="M")
        if m.year>=2014:
            w,info=dynamic_weights(ic,m-1)
            r=pd.DataFrame(x["ranks"])
            out[x["month"]]=(r,w)
        ic.loc[m]=pd.Series(x["ic"],dtype=float)
    return out

def codes(r,w):return set(select(r,w).code)
def main(base,repair):
    a=plans(history(base)); b=plans(history(base,repair)); records=[]
    assert set(a)==set(b) and len(a)==155
    for m in a:
        if not ("201611"<=m<="201810" or m.startswith("2024")):continue
        r0,w0=a[m];r1,w1=b[m]
        c0,c1=codes(r0,w0),codes(r1,w1)
        cr,cw=codes(r1,w0),codes(r0,w1)
        f0=r0.set_index("code");f1=r1.set_index("code");common=f0.index.intersection(f1.index)
        d=(f1.loc[common,[*FIVE,"S"]]-f0.loc[common,[*FIVE,"S"]]).abs()
        scores=select(r1,w1)
        item={"month":m,"candidateBefore":len(r0),"candidateAfter":len(r1),"candidatesAdded":len(set(r1.code)-set(r0.code)),"candidatesRemoved":len(set(r0.code)-set(r1.code)),
             "selectedOverlap":len(c0&c1),"sameWeightsRankOnlyOverlap":len(c0&cr),"sameRanksWeightOnlyOverlap":len(c0&cw),
             "meanRankAbsoluteChange":{k:float(d[k].mean()) for k in d},"weightChange":dict(zip(FIVE,map(float,w1-w0))),
             "newWeight":dict(zip(FIVE,map(float,w1))),"twentiethScore":float(scores.score.iloc[-1])}
        print(json.dumps(item,allow_nan=False),flush=True);records.append(item)
    out={"scope":"original versus repaired research artifacts; no access to author private stock lists; not source-equivalence proof",
         "ruleReference":"Guide sections 1,12.4 explicitly allow retrying outstanding orders during month; no new orders or daily rebalancing",
         "months":records,"monthsAudited":len(records),"monthsChanged":sum(x["selectedOverlap"]<20 for x in records),
         "totalRosterSlotsChanged":sum(20-x["selectedOverlap"] for x in records)}
    Path("focused-rank-attribution.json").write_text(json.dumps(out,allow_nan=False))
    print(json.dumps({k:v for k,v in out.items() if k!="months"}),flush=True)
if __name__=="__main__":main(Path(sys.argv[1]),Path(sys.argv[2]))
