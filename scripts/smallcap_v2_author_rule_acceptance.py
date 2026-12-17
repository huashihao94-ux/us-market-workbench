"""Final author-rule historical acceptance; no arbitrary database completeness threshold."""
import json,sys,math
from pathlib import Path
import numpy as np
import pandas as pd
from smallcap_v2_full_history_research import unseal,seal
from smallcap_v2_factors import FIVE,dynamic_weights,select,FALLBACK

def main(root,comparison_path):
    records=[]
    for y in range(2013,2027):
        x=unseal(root/f"year-{y}.enc")
        assert x["year"]==y
        records.extend(x["records"])
    idx=pd.PeriodIndex([r["month"][:4]+"-"+r["month"][4:] for r in records],freq="M")
    assert idx.equals(pd.period_range("2013-01","2026-11",freq="M"))
    ic=pd.DataFrame(columns=FIVE,dtype=float)
    plans=[]; n_fallback=0; min_candidates=100000
    for m,row in zip(idx,records):
        assert row["signal"]<row["days"][0] and row["days"]==sorted(set(row["days"]))
        if m.year>=2014:
            w,info=dynamic_weights(ic,m-1)
            assert len(ic.loc[:m-1])>=12 and math.isclose(float(w.sum()),1,abs_tol=1e-9)
            assert min(w)>=-1e-10
            n_fallback+=int(info["fallback"])
            if info["fallback"]:assert np.allclose(w,FALLBACK)
            raw=pd.DataFrame(row["ranks"])
            assert raw.code.is_unique and len(raw)>=20
            assert np.isfinite(raw[[*FIVE,"S"]].to_numpy()).all()
            assert ((raw[[*FIVE,"S"]]>=0)&(raw[[*FIVE,"S"]]<=1)).all().all()
            chosen=select(raw,w)
            assert len(chosen)==20 and chosen.code.is_unique
            min_candidates=min(min_candidates,len(raw))
            plans.append({"signal":row["signal"],"execution":row["days"][0],"codes":chosen.code.tolist(),"weights":dict(zip(FIVE,map(float,w)))})
        ic.loc[m]=pd.Series(row["ic"],dtype=float)
    assert len(plans)==155
    cmp=json.loads(comparison_path.read_text())
    assert cmp["fullV2ContinuousResearch"]["months"]==155
    exact=cmp["authorExactWindow"]
    assert exact["start"]=="20140102" and exact["end"]=="20261127"
    assert exact["full"]["sessions"]==exact["dynamic"]["sessions"]==3137
    assert cmp["drawdownWindowAudit"]["independentTargetsChecked"]==27
    out={"scope":"historical author-rule calculation acceptance, not author proprietary data equivalence or live execution certification",
         "months":155,"dailySessions":3137,"minimumCandidateCount":min_candidates,"twentyStockListsVerified":155,
         "weightFallbackMonths":n_fallback,"ruleChecksPassed":True,"historicalRuleRunIDs":[50050342038,50072617240,50079087625,50081754250],
         "authorRequiredDataRule":"exclude missing mandatory factors; lawful optional factor neutral fallbacks; no global coverage threshold",
         "sourceParityVerified":False,"productionMerged":False,
         "latestHistoricalHoldingMonth":"2026-11","lastHistoricalSignal":plans[-1]["signal"],
         "full":exact["full"],"dynamic":exact["dynamic"],
         "remainingSourceLeads":159,"remainingSourceLeadsAreAcceptanceGate":False,
         "limitations":["Author's exact original stock lists and vendor archive unavailable","Source version and identity equivalence not certified","No actual trading or live December list verified"]}
    seal(Path("author-historical-rosters.enc"),{"plans":plans})
    Path("author-rule-acceptance.json").write_text(json.dumps(out,allow_nan=False))
    print(json.dumps(out,allow_nan=False),flush=True)
if __name__=="__main__":main(Path(sys.argv[1]),Path(sys.argv[2]))
