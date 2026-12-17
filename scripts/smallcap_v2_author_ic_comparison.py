"""Compare author published factor IC statistics and reproduce monthly weights using existing encrypted ranks."""
import json,sys
from pathlib import Path
import numpy as np
import pandas as pd
from smallcap_v2_full_history_research import unseal
from smallcap_v2_factors import FIVE,dynamic_weights
AUTHOR={"D":(.04,.68),"V":(.06,.64),"H":(.02,.59),"L":(.06,.68),"J":(-.04,.37)}
def main(root):
    rows=[]
    for y in range(2013,2027):
        x=unseal(root/f"year-{y}.enc")
        assert x["year"]==y
        rows.extend(x["records"])
    idx=pd.PeriodIndex([r["month"][:4]+"-"+r["month"][4:] for r in rows],freq="M")
    assert idx.equals(pd.period_range("2013-01","2026-11",freq="M"))
    ic=pd.DataFrame([r["ic"] for r in rows],index=idx,dtype=float).reindex(columns=FIVE)
    stats={}
    for k in FIVE:
        x=ic.loc["2014-01":,k].dropna()
        stats[k]={"mean":float(x.mean()),"positiveShare":float((x>0).mean()),"months":len(x),
                  "authorMean":AUTHOR[k][0],"authorPositiveShare":AUTHOR[k][1],
                  "t":float(x.mean()/x.std(ddof=1)*np.sqrt(len(x))) if x.std(ddof=1)>0 else None}
    w={}
    for m in idx[12:]:
        weights,diagnostic=dynamic_weights(ic,m-1)
        w[str(m)]={"internalWeights":dict(zip(FIVE,map(float,weights))),"fallback":bool(diagnostic["fallback"])}
    out={"factorIC":stats,"monthlyWeights":w,
         "valueLowVolICCorrelation":float(ic.loc["2014-01":,["V","L"]].corr().iloc[0,1]),
         "authorValueLowVolICCorrelation":.87,
         "2026OctoberSignalWeights":w["2026-11"],
         "author2026OctoberSignalWeights":{"D":.40,"V":.01,"H":0.,"L":.08,"J":.51},
         "scope":"author published aggregate IC comparison; raw source data and exact author's stock lists not available"}
    Path("author-ic-comparison.json").write_text(json.dumps(out,allow_nan=False))
    print(json.dumps({k:v for k,v in out.items() if k!="monthlyWeights"},allow_nan=False))
if __name__=="__main__":main(Path(sys.argv[1]))
