"""Compare frozen ranking archives. Aggregate diagnostics only, no holdings/issuer rows."""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
from smallcap_v2_full_history_research import unseal
from smallcap_v2_factors import FIVE,dynamic_weights,select

def load(path):
    ic=pd.DataFrame(columns=FIVE,dtype=float)
    out={}
    for p in sorted(Path(path).glob("year-*.enc")):
        for x in unseal(p)["records"]:
            m=pd.Period(x["month"][:4]+"-"+x["month"][4:],freq="M")
            r=pd.DataFrame(x["ranks"])
            w,_=dynamic_weights(ic,m-1)
            ic.loc[m]=pd.Series(x["ic"],dtype=float)
            out[x["month"]]=(r.set_index("code"),ic.loc[m].to_numpy(dtype=float),w,set(select(r,w).code))
    return out

def compare(a,b,label):
    months=sorted(set(a)&set(b))
    rows=[]
    for m in months:
        if m<"201401":continue
        ar,ai,aw,aset=a[m];br,bi,bw,bset=b[m]
        common=ar.index.intersection(br.index)
        changes=(ar.loc[common,FIVE+["S"]]-br.loc[common,FIVE+["S"]]).abs()
        rows.append(dict(month=m,add=len(br.index.difference(ar.index)),remove=len(ar.index.difference(br.index)),
          sameSelected=len(aset&bset),icDelta=dict(zip(FIVE,(bi-ai).tolist())),
          weightDeltaL1=float(np.abs(bw-aw).sum()),
          meanAbsScoreDelta=changes.mean().to_dict()))
    focus=[r for r in rows if "201611"<=r["month"]<="201810"]
    print(json.dumps({"archiveRankComparison":{"variant":label,"months":len(rows),
      "meanSelectedOverlap":float(np.mean([r["sameSelected"] for r in rows])),
      "focusMeanSelectedOverlap":float(np.mean([r["sameSelected"] for r in focus])),
      "focusICMeanAbsDelta":{k:float(np.mean([abs(r["icDelta"][k]) for r in focus])) for k in FIVE},
      "focus":focus}}),flush=True)

if __name__=="__main__":
    a=load(sys.argv[1]);compare(a,load(sys.argv[2]),"added verified dividend evidence");compare(a,load(sys.argv[3]),"financial disclosure fix")
