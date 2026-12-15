"""Locate 2014 target ranking exposure to historically incomplete financial inputs."""
import json
from pathlib import Path
import sys
import pandas as pd
from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, dynamic_weights, select
from smallcap_v2_jan2014_pilot import PREHEAT, SIGNAL
from smallcap_v2_offline_audit import (archived_universe_smoke, archived_volatility_smoke, archived_dividend_smoke,
    real_financial_feature_smoke, archived_residual_inputs)
from smallcap_v2_warmup import open_shards, positive
from smallcap_v2_preheat_dividend import evidence

def main(root, stamp):
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    meta=root/"metadata.enc.json"
    t=pd.Timestamp(stamp)
    pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
    data=real_financial_feature_smoke(finance,market,pool=pool,signal=t.date())
    caps={c:mc for c,mc in zip(data.code,data.MC) if positive(mc)}
    data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,signal=t.date(),
                                                  certified_stock_only=evidence(root)))
    data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=stamp))
    r,_=archived_residual_inputs(market,meta,set(data.code),mark=stamp,
         start=(t.to_period("M")-36).start_time.strftime("%Y%m%d"))
    data["Jraw"]=data.code.map(r)
    candidates,_,audit=candidate_scores(data)
    fields=[k for k in REQUIRED if k!="D"]
    gaps=data[fields].isna()
    counts=gaps.sum(axis=1)
    diagnostics={"signal":stamp,"pool":len(data),"eligible":audit["candidates"],
        "financialInputsMissingAny":int(counts.gt(0).sum()),
        "financialInputsMissingWithDividendAlreadyAvailable":int((counts.gt(0)&data.D.notna()).sum()),
        "onlyDividendMissing":int((counts.eq(0)&data.D.isna()).sum()),
        "missingFinancialFields":{k:int(gaps[k].sum()) for k in fields},
        "exactlyOneFinancialFieldMissingWithDividendAvailable":{k:int((gaps[k]&counts.eq(1)&data.D.notna()).sum()) for k in fields},
        "missingIndustryAmongEligible":int(candidates.industry.isna().sum())}
    if stamp==SIGNAL:
        weights,_=dynamic_weights(pd.DataFrame(PREHEAT,index=pd.period_range("2013-01","2013-12",freq="M"),
                                   columns=FIVE),"2013-12")
        old=select(candidates,weights)
        neutral=candidates.assign(S=.5)
        new=select(neutral,weights)
        diagnostics["industryRankingCounterfactualJan"]={"replacements":len(set(new.code)-set(old.code)),
                "scope":"omit industry size contribution for sensitivity only; not an alternative formal rule"}
    print(json.dumps({"financialGate2014Audit":diagnostics}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),sys.argv[2])
