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

from smallcap_v2_financials import versions
from smallcap_v2_offline_audit import ENDPOINTS, candidate
from collections import Counter
import math

def v1_reason(income, signal):
    if income.empty:
        return "no_normalized_income"
    t=pd.Timestamp(signal)
    book=versions(income,t,latest=True)
    eligible=[period for period in book if period.end_time.normalize()>=t-pd.DateOffset(years=1)]
    if not eligible:
        return "no_recent_point_in_time_income"
    q=max(eligible)
    needs=[q] if q.quarter==4 else [q,q-q.quarter,q-4]
    if any(x not in book for x in needs):
        return "missing_ttm_reporting_period"
    values=[book[x].get("NI",float("nan")) for x in needs]
    if any(not math.isfinite(x) for x in values):
        return "missing_or_conflicting_net_income_field"
    ni=values[0] if len(values)==1 else values[0]+values[1]-values[2]
    return "positive" if ni>0 else "explicit_nonpositive_profit"

def explain_financial_features(conn, market, pool=None, signal=None):
    """Exercise the production financial formula with real as-of inputs, not a backtest."""
    from collections import defaultdict
    from datetime import date
    import math
    import pandas as pd
    from smallcap_v2_financials import financial_features

    signal = signal or date(2016, 6, 30)
    cutoff = signal.strftime("%Y%m%d")
    schema = {
        "income_vip": ("income", ("NI","REV","TR","COST")),
        "balancesheet_vip": ("balance", ("ASSET","EQUITY")),
        "cashflow_vip": ("cash", ("OCF",)),
        "fina_indicator_vip": ("extra", ("EX",)),
    }
    per_endpoint = {ep:defaultdict(list) for ep in ENDPOINTS}
    counts = Counter()
    for ep,key,encoded in conn.execute("SELECT endpoint,query_key,raw FROM source_data WHERE query_key>=? AND query_key<?",
                                      ((pd.Timestamp(signal)-pd.DateOffset(years=4,months=3)).strftime("%Y%m%d"), cutoff)):
        _, fields = schema[ep]
        for raw in json.loads(encoded):
            item = candidate(ep, raw, key, Counter())
            if not item:
                continue
            (issuer,period),(effective,typ,vals) = item
            if effective >= signal:
                counts["excludedNotKnownAtSignal"] += 1
                continue
            # Report-type handling for version-specific inputs is an acceptance
            # blocker, not an implicit transformation of comparative restatements.
            stamp = effective.strftime("%Y%m%d")
            per_endpoint[ep][issuer].append(dict(zip(fields,vals), period=period.strftime("%Y%m%d"),
                                                   ann_date=stamp,f_ann_date=stamp,report_type=typ))
    # Exact-date close market cap, in CNY 10,000s per Tushare daily_basic doc 32.
    found = market.execute("SELECT raw, rows FROM source_data WHERE endpoint=? AND query_key=?",
                           ("daily_basic",cutoff)).fetchall()
    if len(found) != 1:
        raise ValueError("exact-date market cap partition missing or ambiguous")
    mrows=json.loads(found[0][0])
    if len(mrows) != found[0][1] or not mrows:
        raise ValueError("invalid market cap partition")
    market_caps = {}
    seen_codes=set()
    for row in mrows:
        issuer = row["ts_code"]
        if str(row["trade_date"]) != cutoff or issuer in seen_codes:
            raise ValueError("market cap rows have wrong date or duplicate code")
        seen_codes.add(issuer)
        try:
            mc=float(row["total_mv"])*10000
        except (ValueError,TypeError):
            continue
        if math.isfinite(mc) and mc > 0:
            market_caps[issuer]=mc
    original = set.intersection(*(set(x) for x in per_endpoint.values()))
    common = sorted(original.intersection(market_caps))
    counts["exactSignalDateMarketCaps"] = len(market_caps)
    counts["financialIssuerOverlapBeforeMarketJoin"] = len(original)
    counts["financialIssuersWithoutExactSignalMarketCap"] = len(original) - len(common)
    if len(common) < 60:
        raise AssertionError("insufficient covered issuers for feature test")
    # Evenly sample overlapping archive issuers, not the actual strategy universe.
    sample = [common[(i * len(common)) // 60] for i in range(60)]
    metrics = Counter()
    if pool is not None:
        row_inputs = []
        for code, mc, industry in pool.itertuples(index=False, name=None):
            inputs = {schema[ep][0]:pd.DataFrame(rows.get(code, []), columns=[*schema[ep][1], 'period', 'ann_date', 'f_ann_date', 'report_type'])
                      for ep,rows in per_endpoint.items()}
            row_inputs.append(dict(code=code, MC=mc, industry=industry, **financial_features(inputs, signal, mc),v1Reason=v1_reason(inputs["income"],signal)))
        return pd.DataFrame(row_inputs)
    for issuer in sample:
        inputs = {schema[ep][0]:pd.DataFrame(rows[issuer]) for ep,rows in per_endpoint.items()}
        mc = market_caps[issuer]
        out = financial_features(inputs, signal, mc)
        check = financial_features(inputs, signal, mc*2)
        for k in ("V1","V2","V3"):
            if math.isfinite(out[k]):
                if not math.isclose(out[k],check[k]*2,rel_tol=1e-12):
                    raise AssertionError("valuation denominator not applied")
                counts["verifiedFiniteValuationRatios"] += 1
        for k,v in out.items():
            if k != "BADsync" and math.isfinite(v):
                metrics[k] += 1
        counts["issuersWithFiniteQualityGrowthOrWeaknessMetric"] += any(
            math.isfinite(out[k]) for k in ("M1","M2","M3","Q1","Q2","Q3","G1","G2"))
        counts["weakEarningsFlag"] += int(out["BADsync"])
    if not counts["verifiedFiniteValuationRatios"] or not counts["excludedNotKnownAtSignal"]:
        raise AssertionError("historical financial smoke did not exercise real data")
    return {"signal":signal.isoformat(),"overlappingArchiveIssuers":len(common),"sampledIssuers":len(sample),
            "finiteFeatures":dict(metrics),"counts":dict(counts),"scope":"financial-formulas-with-real-market-cap-no-universe-or-execution"}


def main(root, stamp):
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    meta=root/"metadata.enc.json"
    t=pd.Timestamp(stamp)
    pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
    data=explain_financial_features(finance,market,pool=pool,signal=t.date())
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
    key_fields=[k for k in fields if k!="V1"]
    cohort=data[data.V1.isna() & data.D.notna() & data[key_fields].notna().all(axis=1)]
    if ((data["v1Reason"]=="positive") != data.V1.notna()).any():
        raise ValueError("reason classifier does not reproduce authoritative V1 engine")
    diagnostics["v1OnlyGapReasons"]=dict(Counter(cohort.v1Reason))
    diagnostics["v1AllGapReasons"]=dict(Counter(data.loc[data.V1.isna(),"v1Reason"]))
    if stamp==SIGNAL:
        weights,_=dynamic_weights(pd.DataFrame(PREHEAT,index=pd.period_range("2013-01","2013-12",freq="M"),
                                   columns=FIVE),"2013-12")
        old=select(candidates,weights)
        neutral=candidates.assign(S=.5)
        new=select(neutral,weights)
        diagnostics["industryRankingCounterfactualJan"]={"replacements":len(set(new.code)-set(old.code)),
                "scope":"omit industry size contribution for sensitivity only; not an alternative formal rule"}
    print(json.dumps({"v1Gap2014Audit":diagnostics}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),sys.argv[2])
