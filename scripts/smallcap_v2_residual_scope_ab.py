"""A/B residual input check: market/size/industry peers unchanged; stock's own returns unmasked."""
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd

from smallcap_v2_factors import FIVE, candidate_scores, dynamic_weights, select
from smallcap_v2_jan2014_pilot import PREHEAT, SIGNAL
from smallcap_v2_offline_audit import (archived_universe_smoke, archived_volatility_smoke,
    archived_dividend_smoke, real_financial_feature_smoke, archived_residual_inputs)
from smallcap_v2_warmup import open_shards, positive
from smallcap_v2_preheat_dividend import evidence

def paired_residual_inputs(market, metadata, target_codes, mark="20160630", start="20130701"):
    """Fit the documented residual factor; all candidate results stay private."""
    import numpy as np
    import pandas as pd
    from smallcap_v2_factors import explanation, monthly_returns, residual_momentum
    price_by_day={}; factor_by_day={}
    def positive(value):
        return isinstance(value,(int,float)) and np.isfinite(value) and value>0
    for ep, day, raw, n in market.execute(
            "SELECT endpoint,query_key,raw,rows FROM source_data "
            "WHERE endpoint IN ('daily','adj_factor') AND query_key BETWEEN ? AND ?",(start,mark)):
        rows=json.loads(raw)
        if len(rows)!=n or len({row["ts_code"] for row in rows})!=n or any(row["trade_date"]!=day for row in rows):
            raise ValueError("invalid historical return observations")
        if ep=="daily":
            price_by_day[day]={row["ts_code"]:row["close"] for row in rows
                               if positive(row.get("vol")) and positive(row.get("close"))}
        else:
            factor_by_day[day]={row["ts_code"]:row["adj_factor"] for row in rows if positive(row.get("adj_factor"))}
    if set(price_by_day)!=set(factor_by_day) or not price_by_day or max(price_by_day)!=mark:
        raise ValueError("price and adjustment archive dates disagree")
    days=sorted(price_by_day)
    adjusted=[]; gaps=[]
    for day in days:
        price,factor=price_by_day.pop(day),factor_by_day.pop(day)
        adjusted.append({code:p*factor[code] for code,p in price.items() if code in factor})
        gaps.append({code:True for code in price.keys()-factor.keys()})
    df=pd.DataFrame(adjusted,index=days,dtype=float)
    grouping=pd.PeriodIndex(pd.to_datetime(days,format="%Y%m%d"),freq="M")
    last_day=dict(zip(grouping,days))
    published=pd.DataFrame(gaps,index=days).eq(True)
    has_gap=published.groupby(grouping).any().reindex(columns=df.columns,fill_value=False)
    prev=df.ffill().shift(1)
    had_prior=prev.groupby(grouping).nth(0).notna()
    had_prior.index=pd.PeriodIndex(pd.to_datetime(had_prior.index,format="%Y%m%d"),freq="M")
    r=monthly_returns(df.div(prev)-1).where(had_prior & ~has_gap)
    t=pd.Period(pd.to_datetime(mark,format="%Y%m%d"),freq="M")
    usable=[]
    xs={}
    for month in r.index:
        preceding=last_day.get(month-1)
        if preceding is None:
            continue
        members=archived_universe_smoke(market,metadata,mark=preceding,for_members=True)
        ret=r.loc[month].where(r.loc[month]>-1)
        mkt,smb,industry=explanation(members,ret)
        if not (np.isfinite(mkt) and np.isfinite(smb)):
            continue
        valid_codes=set(members.loc[members.size_group!="micro","code"])
        xs[month]=(mkt,smb,industry,ret,ret.where(ret.index.isin(valid_codes)))
        usable.append(month)
    scores={"legacy":{},"reviewed":{}}
    extra_observations=0
    for code in target_codes:
        for name,slot in (("legacy",4),("reviewed",3)):
            h=pd.DataFrame.from_dict({m:{"R":row[slot].get(code,np.nan),"MKT":row[0],
                    "SMB":row[1],"IND":row[2].get(code,np.nan)} for m,row in xs.items()},orient="index")
            if h.empty:
                raise ValueError("missing regressors")
            if name=="reviewed":
                legacy_missing=[not np.isfinite(row[4].get(code,np.nan)) for row in xs.values()]
                extra_observations+=int((h.R.notna().to_numpy() & legacy_missing).sum())
            val=residual_momentum(h,t)
            if np.isfinite(val):
                scores[name][code]=val
    return scores,extra_observations

def main(root,stamp):
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    meta=root/"metadata.enc.json"
    t=pd.Timestamp(stamp)
    pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
    data=real_financial_feature_smoke(finance,market,pool=pool,signal=t.date())
    caps={code:mc for code,mc in zip(data.code,data.MC) if positive(mc)}
    data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,signal=t.date(),
                certified_stock_only=evidence(root)))
    data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=stamp))
    start=(pd.Period(t,freq="M")-36).start_time.strftime("%Y%m%d")
    groups,extra=paired_residual_inputs(market,meta,set(data.code),mark=stamp,start=start)
    old=groups["legacy"]; new=groups["reviewed"]
    if stamp==SIGNAL:
        official,_=archived_residual_inputs(market,meta,set(data.code),mark=stamp,start=start)
        if old.keys()!=official.keys() or any(abs(old[k]-official[k])>1e-12 for k in old):
            raise ValueError("legacy residual path failed reproducibility")
    ranks={}
    for name,scores in groups.items():
        data["Jraw"]=data.code.map(scores)
        ranks[name],_,_=candidate_scores(data)
    a=ranks["legacy"].set_index("code")
    b=ranks["reviewed"].set_index("code")
    if set(a.index)!=set(b.index):
        raise ValueError("residual-only difference must not change candidate eligibility")
    report={"signal":stamp,"candidates":len(a),"extraOwnHistoryObservations":extra,
        "legacyFiniteResidual":len(old),"reviewedFiniteResidual":len(new),
        "changedRawScoresInCandidates":sum(k in a.index for k in old.keys()^new.keys())
             +sum(k in a.index and abs(old[k]-new[k])>1e-12 for k in old.keys()&new.keys()),
        "changedResidualRankInCandidates":int((a.J.sub(b.J).abs()>1e-12).sum())}
    if stamp==SIGNAL:
        ic=pd.DataFrame(PREHEAT,index=pd.period_range("2013-01","2013-12",freq="M"),columns=FIVE)
        weights,_=dynamic_weights(ic,"2013-12")
        rosters=[set(select(ranks[n],weights).code) for n in ("legacy","reviewed")]
        report["janTargetReplacementsFixedWeights"]=len(rosters[1]-rosters[0])
    print(json.dumps({"residualScopeAB":report}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),sys.argv[2])
