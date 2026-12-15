"""Find precise published fields behind the isolated accrual-momentum gate."""
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import sys

import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_financials import versions
from smallcap_v2_factors import REQUIRED
from smallcap_v2_offline_audit import (candidate, ENDPOINTS, archived_universe_smoke, archived_dividend_smoke)
from smallcap_v2_warmup import open_shards, positive
from smallcap_v2_preheat_dividend import evidence

def m1_audit(tables,signal):
    s=pd.Timestamp(signal)
    books={k:versions(v,s,extra=k=="extra") for k,v in tables.items()}
    qset=[q for q in books["income"] if q.end_time.normalize()>=s-pd.DateOffset(years=1)]
    if not qset:
        return {"reason":"no_recent_original_income_anchor","fields":[]}
    q=max(qset)
    quarters={q,q-1,q-4,q-5}
    periods=sorted(quarters | {z-1 for z in quarters if z.quarter!=1})
    wanted=[("balance","ASSET",q-4)]+[(src,k,p) for p in periods for src,k in (("income","NI"),("extra","EX"))]
    gaps=[]
    for src,k,period in wanted:
        row=books[src].get(period,{})
        val=row.get(k,float("nan"))
        reason=("missing_period" if not row else "missing_or_ambiguous_value") if not math.isfinite(val) else (
               "nonpositive_assets" if k=="ASSET" and val<=0 else None)
        if reason:
            gaps.append([src,k,str(period),reason])
    return {"anchor":str(q),"reason":"requirements_failed" if gaps else "requirements_available","fields":gaps}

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
            row_inputs.append(dict(code=code, MC=mc, industry=industry, **financial_features(inputs, signal, mc),m1Audit=m1_audit(inputs,signal)))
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

def main(root,dest):
    stamp="20131231"
    signal=datetime.strptime(stamp,"%Y%m%d").date()
    market=open_shards(root,"market","market_2014")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    meta=root/"metadata.enc.json"
    pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
    data=explain_financial_features(finance,market,pool=pool,signal=signal)
    caps={c:mc for c,mc in zip(data.code,data.MC) if positive(mc)}
    data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,signal=signal,certified_stock_only=evidence(root)))
    cohort=data[data.M1.isna()&data[[k for k in REQUIRED if k!="M1"]].notna().all(axis=1)]
    if len(cohort)!=38:
        raise ValueError("control does not reproduce known 38 isolated M1 gaps")
    if any(x["reason"]=="requirements_available" for x in cohort.m1Audit):
        raise ValueError("missing M1 proxy not fully reconciled")
    reasons=Counter(tuple(item) for x in cohort.m1Audit for item in x["fields"])
    details=[{"code":row.code,**row.m1Audit} for row in cohort.itertuples()]
    tallies=Counter(row["reason"] for row in details)
    report={"signal":stamp,"isolatedSymbols":len(details),"classification":dict(tallies),
            "periodFieldCounts":[{"source":k[0],"field":k[1],"period":k[2],"reason":k[3],"count":n}
                                for k,n in reasons.most_common()]}
    payload={"summary":report,"records":details}
    key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    nonce=os.urandom(12)
    dest.write_bytes(nonce+AESGCM(key).encrypt(nonce,json.dumps(payload).encode(),b"m1-2013-asof-gap-v1"))
    print(json.dumps({"first2014EarningsMomentumGap":report}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
