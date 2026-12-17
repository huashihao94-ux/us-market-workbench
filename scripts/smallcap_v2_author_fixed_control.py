"""Author Table 4-1 fixed-weight control; no production changes.
Read exactly the prior frozen ranks and test the documented fallback weights.
The daily ledger and all other rules are shared with the dynamic model.
"""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
import smallcap_v2_full_history_research as research
from smallcap_v2_factors import FIVE,FALLBACK,dynamic_weights,select

def main(root,rank_dir):
    ic=pd.DataFrame(columns=FIVE,dtype=float)
    overlap=[]
    for year in range(2013,2027):
        for x in research.unseal(rank_dir/f"year-{year}.enc")["records"]:
            m=pd.Period(x["month"][:4]+"-"+x["month"][4:],freq="M")
            if year>=2014:
                w,info=dynamic_weights(ic,m-1)
                r=pd.DataFrame(x["ranks"])
                a,b=set(select(r,w).code),set(select(r,FALLBACK).code)
                overlap.append({"month":x["month"],"sameNames":len(a&b),
                    "weights":dict(zip(FIVE,w.tolist())),"fallback":info["fallback"]})
            ic.loc[m]=pd.Series(x["ic"],dtype=float)
    z=ic.loc["2014-01":"2026-11"]
    print(json.dumps({"authorFactorICComparison":{"months":len(z),
        "mean":z.mean().to_dict(),"positiveShare":(z>0).sum().div(z.count()).to_dict(),
        "missing":int(z.isna().sum().sum()),"valueLowVolCorrelation":float(z.V.corr(z.L)),
        "fixedVersusDynamicOverlapAll":float(np.mean([x["sameNames"] for x in overlap])),
        "fixedVersusDynamicOverlap2017_2018":float(np.mean([x["sameNames"] for x in overlap if "201701"<=x["month"]<="201812"])),
        "monthly2017_2018":[x for x in overlap if "201701"<=x["month"]<="201812"]}}),flush=True)
    def fixed(ic,m):
        return FALLBACK.copy(),{"fallback":False,"finalWeights":dict(zip(FIVE,FALLBACK*5/6))}
    research.dynamic_weights=fixed
    print(json.dumps({"diagnosticVariant":"author Table 4-1 fixed weights plus its own same-list volatility; no production change"}),flush=True)
    research.replay(root,rank_dir)

if __name__=="__main__":
    main(Path(sys.argv[1]),Path(sys.argv[2]))
