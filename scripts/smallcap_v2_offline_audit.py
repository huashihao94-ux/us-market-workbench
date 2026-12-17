"""Read the existing authenticated archive, emitting only quality counts."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys

from smallcap_v2_bulk_collect import restore

ENDPOINTS = {"income_vip", "balancesheet_vip", "cashflow_vip", "fina_indicator_vip"}

def date_or_none(value):
    if value is None:
        return None
    s=str(value)
    if len(s)!=8 or not s.isdecimal():
        return None
    try:
        return datetime.strptime(s,"%Y%m%d").date()
    except ValueError:
        return None

def audit(conn):
    counts={ep:Counter() for ep in ENDPOINTS}
    for endpoint,key,encoded,count in conn.execute(
        "SELECT endpoint, query_key, raw, rows FROM source_data"):
        if endpoint not in counts:
            raise ValueError("unexpected archive endpoint")
        c=counts[endpoint]
        c["partitions"]+=1
        raw=json.loads(encoded)
        if not isinstance(raw,list) or len(raw)!=count:
            raise ValueError("corrupt archive partition")
        seen=Counter()
        first_seen={}
        for row in raw:
            as_of=date_or_none(row.get("f_ann_date")) or date_or_none(row.get("ann_date"))
            period=date_or_none(row.get("end_date"))
            code=row.get("ts_code")
            c["rows"]+=1
            c["missingPublicationDate"]+=int(not as_of)
            c["wrongReportPeriod"]+=int(not period or period.strftime("%Y%m%d")!=str(key))
            c["publicationNotAfterPeriodEnd"]+=int(bool(as_of and period and as_of<=period))
            if code and period and as_of:
                k=(code, period)
                seen[k]+=1
                if k in first_seen and first_seen[k]!=as_of:
                    c["rowsWithAlternativePublicationDate"]+=1
                first_seen.setdefault(k,as_of)
        c["issuerPeriodsWithMultipleRows"]+=sum(n>1 for n in seen.values())
    return {k:dict(v) for k,v in sorted(counts.items())}

# Tushare cumulative consolidated types: https://tushare.pro/document/2?doc_id=33
# Type 4 is a later comparative restatement, never an original filing.
ORIGINAL_TYPES = {"1", "5"}
ASOF_TYPES = ORIGINAL_TYPES | {"4"}
METRICS = {
    "income_vip": ("n_income_attr_p", "revenue", "total_revenue", "oper_cost"),
    "balancesheet_vip": ("total_assets", "total_hldr_eqy_exc_min_int"),
    "cashflow_vip": ("n_cashflow_act",),
    "fina_indicator_vip": ("extra_item",),
}

def candidate(endpoint, row, key, counts):
    period = date_or_none(row.get("end_date"))
    issuer = row.get("ts_code")
    if not isinstance(issuer, str) or not issuer or not period or period.strftime("%Y%m%d") != str(key):
        counts["invalidIssuerOrPeriod"] += 1
        return None
    extra = endpoint == "fina_indicator_vip"
    typ = "indicator" if extra else str(row.get("report_type", ""))
    counts["type_" + (typ if typ in ASOF_TYPES or extra else "excluded")] += 1
    if not extra and typ not in ASOF_TYPES:
        return None
    ann = date_or_none(row.get("ann_date"))
    actual = ann if extra else date_or_none(row.get("f_ann_date"))
    # Missing actual publication for statements stays unresolved; do not use an estimate.
    effective = max(ann, actual) if ann and actual else actual
    if not effective or effective < period:
        counts["invalidOrUnconfirmedDisclosure"] += 1
        return None
    values = tuple(row.get(f) for f in METRICS[endpoint])
    if all(v is None for v in values):
        counts["emptyMetricRows"] += 1
        # Preserve an actual disclosed empty row: it anchors the version and
        # prevents an unauthorized fallback or omission of same-day missing fields.
    return (issuer, period), (effective, typ, values)

def select(candidates, signal, latest):
    eligible = [v for v in candidates if v[0] < signal and (latest or v[1] != "4")]
    if not eligible:
        return "unavailable", None
    eligible_date = (max if latest else min)(v[0] for v in eligible)
    payloads = {v[2] for v in eligible if v[0] == eligible_date}
    if len(payloads) != 1:
        return "conflictingSameDay", None
    return "available", (eligible_date, next(iter(payloads)))

def check_selection():
    from datetime import date
    orig = (date(2014,4,28), "5", (1,))
    restated = (date(2015,4,28), "4", (2,))
    later = (date(2015,4,28), "1", (3,))
    d0, d1 = date(2015,4,28), date(2015,4,29)
    cases = [
        (select([restated,orig],d0,True), ("available",(orig[0],orig[2]))),
        (select([restated,orig],d1,True), ("available",(restated[0],restated[2]))),
        (select([restated,orig],d1,False), ("available",(orig[0],orig[2]))),
        (select([restated],d1,False), ("unavailable",None)),
        (select([restated,later,orig],d1,True), ("conflictingSameDay",None)),
        (select([orig,orig],d0,False), ("available",(orig[0],orig[2]))),
    ]
    fixture={"ts_code":"000001.SZ","end_date":"20140331","ann_date":"20140429",
             "f_ann_date":"20140428","report_type":"1","n_income_attr_p":1}
    x=candidate("income_vip",fixture,"20140331",Counter())
    cases.extend([
        (x[1][0],date(2014,4,29)),
        (candidate("income_vip",dict(fixture, f_ann_date=None),"20140331",Counter()),None),
        (candidate("income_vip",dict(fixture, report_type="2"),"20140331",Counter()),None),
        (candidate("income_vip",dict(fixture, report_type="6"),"20140331",Counter()),None),
    ])
    for actual, expected in cases:
        if actual != expected:
            raise AssertionError("disclosure selection regression")
    return len(cases)

def point_in_time_audit(conn):
    from collections import defaultdict
    from datetime import date
    signals = (date(2014,6,30), date(2016,6,30), date(2017,6,30))
    rows = {ep:defaultdict(list) for ep in ENDPOINTS}
    reasons = {ep:Counter() for ep in ENDPOINTS}
    for endpoint,key,encoded in conn.execute("SELECT endpoint, query_key, raw FROM source_data"):
        for raw in json.loads(encoded):
            entry = candidate(endpoint, raw, key, reasons[endpoint])
            if entry:
                group, version = entry
                rows[endpoint][group].append(version)
    result = {}
    for endpoint,groups in sorted(rows.items()):
        per_cutoff = {}
        for sig in signals:
            totals = Counter()
            for (_,period), versions in groups.items():
                if period >= sig:
                    continue
                first, fv = select(versions,sig,False)
                last, lv = select(versions,sig,True)
                totals["first_" + first] += 1
                totals["latest_" + last] += 1
                if fv and lv and fv[1] != lv[1]:
                    totals["firstVsLatestChanged"] += 1
                if (fv and fv[0] >= sig) or (lv and lv[0] >= sig):
                    raise AssertionError("future disclosure selected")
            per_cutoff[sig.isoformat()] = dict(totals)
        result[endpoint] = {"normalization":dict(reasons[endpoint]), "cutoffs":per_cutoff}
    return result

def real_financial_feature_smoke(conn, market, pool=None, signal=None):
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
            row_inputs.append(dict(code=code, MC=mc, industry=industry, **financial_features(inputs, signal, mc)))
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

def execution_input_smoke(market, execution, orders=None):
    """Inspect actual close inputs across one known signal and next session."""
    import math
    from collections import defaultdict
    from smallcap_v2_account import direction, Mark, Session, Signal, replay_both

    signal, fill = "20160630", "20160701"
    following = market.execute(
        "SELECT min(query_key) FROM source_data WHERE endpoint='daily' AND query_key>?", (signal,)
    ).fetchone()[0]
    if following != fill:
        raise ValueError("unexpected next session in archive")
    def rows(db, ep, date):
        p = db.execute("SELECT raw,rows FROM source_data WHERE endpoint=? AND query_key=?",
                       (ep,date)).fetchall()
        if len(p)!=1:
            raise ValueError("absent or ambiguous execution input partition: " + ep)
        data=json.loads(p[0][0])
        if not isinstance(data,list) or len(data)!=p[0][1]:
            raise ValueError("corrupt execution input partition")
        result=defaultdict(list)
        for row in data:
            if str(row.get("trade_date")) != date or not row.get("ts_code"):
                raise ValueError("invalid execution input row key")
            result[row["ts_code"]].append(row)
        if ep!="suspend_d" and any(len(v)!=1 for v in result.values()):
            raise ValueError("duplicate market observation")
        return result
    prev=rows(market,"daily",signal)
    now=rows(market,"daily",fill)
    prev_adj=rows(market,"adj_factor",signal)
    now_adj=rows(market,"adj_factor",fill)
    limits=rows(execution,"stk_limit",fill)
    suspensions=rows(execution,"suspend_d",fill)
    def pos(record, name):
        try:
            v=float(record[name])
            return v if math.isfinite(v) and v>0 else None
        except (TypeError,ValueError,KeyError):
            return None
    def get(mapping, code):
        return mapping.get(code, [{}])[0]
    counts=Counter()
    marks={}
    codes=set(now)|set(prev)|set(suspensions) if orders is None else set(orders)
    for code in sorted(codes):
        signal_row,trade_row=get(prev,code),get(now,code)
        if code in suspensions:
            counts["suspensionOrResumptionRequiresReconciliation"]+=1
            continue  # partial timing and competing notices need exact reconciliation
        close,preclose=pos(trade_row,"close"),pos(trade_row,"pre_close")
        if not close or not pos(trade_row,"vol"):
            counts["missingExecutableQuote"]+=1
            continue
        if not pos(get(now_adj,code),"adj_factor"):
            counts["missingExactExecutionAdjustment"]+=1
            continue
        boundary=get(limits,code)
        upper,lower=pos(boundary,"up_limit"),pos(boundary,"down_limit")
        if not (upper and lower and upper>=lower):
            counts["unverifiedExactLimits"]+=1
            continue
        basis=bool(pos(signal_row,"close") and pos(get(prev_adj,code),"adj_factor"))
        buy,sell=direction(close,preclose,upper,lower,None,True,False,basis,fill)
        if orders is not None and basis:
            gross=(close*pos(get(now_adj,code),"adj_factor"))/(pos(signal_row,"close")*pos(get(prev_adj,code),"adj_factor"))
            marks[code]=Mark(gross,buy,sell)
        counts["checkedQuotedSecurities"]+=1
        counts["buyPermittedByInputChecks"]+=buy
        counts["sellPermittedByInputChecks"]+=sell
        counts["noVerifiedSignalBasis"]+=not basis
        counts["atUpLimit"]+=int(close>=upper-.0049)
        counts["atDownLimit"]+=int(close<=lower+.0049)
        if (buy and (not basis or close>=upper-.0049)) or (sell and close<=lower+.0049):
            raise AssertionError("execution admitted outside known boundaries")
    if orders is not None:
        pending_inputs=sum(counts[k] for k in ("suspensionOrResumptionRequiresReconciliation","missingExecutableQuote",
                                             "missingExactExecutionAdjustment","unverifiedExactLimits"))
        check_count=counts["checkedQuotedSecurities"]
        if len(codes)!=20 or check_count+pending_inputs!=len(codes):
            raise AssertionError("not all 20 diagnostic orders reconciled")
        account={"state":"insufficient_marks","accountNAVComputed":False}
        if set(marks)==codes:
            signals=[Signal(signal,fill,tuple(sorted(codes)))]
            monthly,full,risk=replay_both([Session(signal,{}),Session(fill,marks)],signals)
            record=full[-1]
            if (monthly[0]["officialTarget"]!=1. or monthly[0]["windowDays"]!=0
                    or not math.isclose(record["nav"],1.-record["fees"],rel_tol=0,abs_tol=1e-10)
                    or not math.isclose(risk[-1]["nav"],record["nav"],rel_tol=0,abs_tol=1e-10)):
                raise AssertionError("initial account fees or warm-up target failed")
            account={"state":"two_dates_real_input_research_only","accountNAVComputed":True,
                     "simulatedHoldings":len(record["holdings"]),
                     "initialStockWeight":round(record["stockWeight"],6),
                     "feesPerUnitStartingNAV":round(record["fees"],7),
                     "cashPerUnitStartingNAV":round(record["cash"],6),
                     "unfilledOrderNotionalPerUnit":round(record["pendingBuy"],6),
                     "accountWarmupDays":monthly[0]["windowDays"],"fullMonthReturnComputed":False}
            # July contains 21 regular sessions and no SSE holiday closures:
            # https://www.sse.com.cn/disclosure/dealinstruc/closed/list/c/c_20160104_4028872.shtml
            from datetime import date
            july=[date(2016,7,d).strftime("%Y%m%d") for d in range(1,32)
                  if date(2016,7,d).weekday()<5]
            archive_days={d for d, in market.execute("SELECT query_key FROM source_data WHERE endpoint='daily' "
                "AND query_key BETWEEN '20160701' AND '20160731'")}
            replay_sessions=[Session(signal,{}),Session(fill,marks)]
            last_px={code:pos(get(now,code),"close")*pos(get(now_adj,code),"adj_factor") for code in codes}
            blocked=None
            if len(july)!=21 or archive_days!=set(july):
                blocked={"reason":"exchange_calendar_or_archive_mismatch"}
            else:
                for day in july[1:]:
                    try:
                        quotes=rows(market,"daily",day); adj=rows(market,"adj_factor",day)
                        exact=rows(execution,"stk_limit",day); halt=rows(execution,"suspend_d",day)
                    except ValueError:
                        blocked={"day":day,"reason":"partition_missing_or_invalid"}
                        break
                    new_marks={}; next_px={}; issues=Counter()
                    for code in codes:
                        if code in halt:
                            issues["suspension_needs_close_reconciliation"]+=1
                            continue
                        quote=get(quotes,code); close=pos(quote,"close")
                        factor=pos(get(adj,code),"adj_factor")
                        if not (close and factor and pos(quote,"vol")):
                            issues["missing_exact_valuation_quote"]+=1
                            continue
                        limit=get(exact,code)
                        up,dn=pos(limit,"up_limit"),pos(limit,"down_limit")
                        if not (up and dn and up>=dn):
                            issues["missing_verified_daily_limit"]+=1
                            continue
                        buy,sell=direction(close,pos(quote,"pre_close"),up,dn,None,True,False,True,day)
                        next_px[code]=close*factor
                        new_marks[code]=Mark(next_px[code]/last_px[code],buy,sell)
                    if issues:
                        blocked={"day":day,"reason":"not_all_names_verified","counts":dict(issues)}
                        break
                    replay_sessions.append(Session(day,new_marks))
                    last_px=next_px
            _,full,risk=replay_both(replay_sessions,signals)
            if any(not math.isclose(x["nav"],y["nav"],rel_tol=0,abs_tol=1e-10) for x,y in zip(full,risk)):
                raise AssertionError("first-cycle risk warm-up should equal full account")
            account["julyResearchReplay"]={"actualExchangeSessionsMarked":len(replay_sessions)-1,
                "expectedSessions":len(july),"lastMarked":replay_sessions[-1].date,
                "blocker":blocked,"fullCalendarMonth":blocked is None,"officialBacktest":False}
            if blocked is None:
                account["julyResearchReplay"]["netReturnToJulyClose"]=round(full[-1]["nav"]-1,7)
                account["julyResearchReplay"]["feesPerUnitStartingNAV"]=round(sum(d["fees"] for d in full),7)
                account["julyResearchReplay"]["lastStockWeight"]=round(full[-1]["stockWeight"],6)
        return {"execution":fill,"targets":len(codes),
                "passesBuyInputGate":counts["buyPermittedByInputChecks"],
                "verifiedInputButBuyDisallowed":check_count-counts["buyPermittedByInputChecks"],
                "unresolvedTradeInputs":pending_inputs,
                "diagnosticCounts":dict(counts),
                "actualOrdersSent":False,"researchAccount":account}
    if not counts["checkedQuotedSecurities"]:
        raise AssertionError("no real execution inputs checked")
    return {"signal":signal,"execution":fill,"counts":dict(counts),
            "scope":"input-rules-only-no-strategy-universe-or-orders"}

def archived_volatility_smoke(market, codes=None, signal="20160630"):
    """Validate the original 252-session formula using exact past close/adjustment pairs."""
    from collections import Counter
    import math
    import pandas as pd
    from smallcap_v2_factors import low_vol
    days=[x[0] for x in market.execute(
        "SELECT query_key FROM source_data WHERE endpoint='daily' AND query_key<=? ORDER BY query_key DESC LIMIT 253",
        (signal,))][::-1]
    if len(days)!=253 or days[-1]!=signal:
        raise ValueError("required trailing price archive is incomplete")
    source={ep:{} for ep in ("daily","adj_factor")}
    def valid_volume(row):
        try:
            value=float(row.get("vol"))
            return math.isfinite(value) and value>0
        except (ValueError,TypeError):
            return False
    for ep,day,payload,n in market.execute(
            "SELECT endpoint,query_key,raw,rows FROM source_data WHERE endpoint IN ('daily','adj_factor') AND query_key BETWEEN ? AND ?",(days[0],days[-1])):
        rows=json.loads(payload)
        if len(rows)!=n or any(str(r.get("trade_date"))!=day for r in rows):
            raise ValueError("wrong trailing price date")
        mapping={r["ts_code"]: (r.get("close") if valid_volume(r) else None) if ep=="daily" else r.get("adj_factor") for r in rows}
        if len(mapping)!=n:
            raise ValueError("duplicate trailing price observation")
        source[ep][day]=mapping
    if any(set(x)!=set(days) for x in source.values()):
        raise ValueError("missing trailing price/adjustment partition")
    rows=[]; counts=Counter()
    scope=sorted(source["daily"][signal] if codes is None else codes)
    def positive(x):
        return isinstance(x,(int,float)) and math.isfinite(x) and x>0
    for day in days:
        price,factor=source["daily"][day],source["adj_factor"][day]
        values={}
        for code in scope:
            p,q=price.get(code),factor.get(code)
            if positive(p) and positive(q):
                values[code]=p*q
            elif positive(p):
                counts["quotedButMissingAdjustment"]+=1
        rows.append(values)
    matrix=pd.DataFrame(rows,index=days).reindex(columns=scope)
    # Use the previous valid adjusted quote for the next observed date;
    # a missing session itself still has no return. This is factor logic,
    # not the account rule that carries unchanged values through suspensions.
    ret=matrix.div(matrix.ffill().shift(1))-1
    out=low_vol(ret.tail(252))
    if not out.notna().any() or (out.dropna()>0).any():
        raise AssertionError("invalid volatility score or no real results")
    counts["signalDayQuotedSecurities"]=len(scope)
    counts["finiteVolatilityScores"]=int(out.notna().sum())
    counts["insufficientObservableReturns"]=int(out.isna().sum())
    if codes is not None:
        return out
    return {"signal":signal,"start":days[0],"actualReturnWindowSessions":252,"counts":dict(counts),
            "scope":"pricing-formula-only-not-eligible-universe-no-portfolio"}

def archived_dividend_smoke(market, archive, caps=None, signal=None, *, certified_stock_only=(), certified_no_event=(), author_baseline=False):
    """Check an exact ex-date window. Baseline uses complete, nontruncated date-axis coverage; strict diagnostic requires independent issuer evidence."""
    from collections import Counter, defaultdict
    from datetime import date, timedelta
    import math
    import pandas as pd
    from smallcap_v2_financials import dividend_yield

    signal=signal or date(2016,6,30)
    start=(pd.Timestamp(signal)-pd.DateOffset(years=1)).date()
    token=lambda d:d.strftime("%Y%m%d")
    days={token(start+timedelta(days=i)) for i in range(1,(signal-start).days+1)}
    counts=Counter()
    known={}
    obs=market.execute("SELECT raw FROM source_data WHERE endpoint='daily_basic' AND query_key=?", (token(signal),)).fetchone()
    if obs is None:
        raise ValueError("exact signal market caps missing")
    for r in json.loads(obs[0]):
        try:
            c=float(r["total_mv"])*10000
            if math.isfinite(c) and c>0:
                known[r["ts_code"]]=c
        except (TypeError,ValueError):
            continue
    if caps is not None:
        known = caps
    yields = {}
    by_code=defaultdict(list)
    rejected=set()
    stock_only=set()
    certified_stock_only=frozenset(certified_stock_only)
    seen=set()
    max_day_rows=0
    for stamp,raw,n in archive.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint='dividend' AND query_key>? AND query_key<=?",(token(start),token(signal))):
        seen.add(stamp)
        max_day_rows=max(max_day_rows,n)
        payload=json.loads(raw)
        if not isinstance(payload,list) or len(payload)!=n:
            raise ValueError("dividend archive count mismatch")
        for r in payload:
            if r.get("ex_date")!=stamp or not r.get("ts_code"):
                raise ValueError("invalid dividend archive row key")
            code=r["ts_code"]
            if code not in known:
                continue
            counts["cashOrStockEventRowsOnCapUniverse"]+=1
            ident=tuple(r.get(k) for k in ("ts_code","end_date","record_date","ex_date","imp_ann_date"))
            if ident in certified_stock_only:
                stock_only.add(code)
                counts["attestedStockOnlyEvents"]+=1
                continue
            rec,pay,ann,period=(date_or_none(r.get(k)) for k in ("record_date","pay_date","imp_ann_date","end_date"))
            try:
                cash=float(r["cash_div_tax"])
                shares=float(r["base_share"])*10000
            except (TypeError,ValueError):
                cash=shares=float("nan")
            primary_valid=(ann is not None and period is not None and ann<=signal)
            if author_baseline:
                # §6.1 specifies cash/base, ex-date, period and known implementation.
                # Optional record/payment dates can be absent; known contradictions
                # and malformed nonempty dates are still not treated as valid.
                optional_dates_valid=all(parsed is not None or r.get(key) in (None,"") for key,parsed in (("record_date",rec),("pay_date",pay)))
                date_valid=(primary_valid and optional_dates_valid and
                            (rec is None or period<rec<=date_or_none(stamp) and ann<=rec) and
                            (rec is None or pay is None or rec<=pay))
            else:
                date_valid=all((rec,pay,ann,period)) and period<rec<=date_or_none(stamp) and ann<=rec<=pay and ann<=signal
            if (r.get("div_proc")!="实施" or not date_valid or
                    not math.isfinite(cash) or cash<0 or not math.isfinite(shares) or shares<=0):
                rejected.add(code)
                counts["unresolvedEventRows"]+=1
                continue
            by_code[code].append(dict(period=token(period),ex_date=stamp,imp_ann_date=token(ann),
                                       cash_total=cash*shares,cash_per_share=cash,base_shares=shares,
                                       record_date=token(rec) if rec else None,pay_date=token(pay) if pay else None))
    counts["expectedCalendarPartitions"]=len(days)
    counts["archivedCalendarPartitions"]=len(seen)
    counts["maxRowsPerDailyDividendPartition"]=max_day_rows
    counts["partitionsAtOrAboveProviderRowLimit"]=archive.execute(
        "SELECT count(*) FROM source_data WHERE endpoint='dividend' AND query_key>? AND query_key<=? AND rows>=2000",
        (token(start),token(signal))).fetchone()[0]
    counts["failedDividendPartitions"]=archive.execute(
        "SELECT count(*) FROM failed_partitions WHERE endpoint='dividend' AND query_key>? AND query_key<=?",
        (token(start),token(signal))).fetchone()[0]
    counts["unresolvedIssuerEventHistories"]=len(rejected)
    counts["noEventObservedNotCertifiedZero"]=len(set(known)-set(by_code)-rejected)
    counts["eventIssuersWithNormalizedInputs"]=len(set(by_code)-rejected)
    if seen!=days:
        if caps is not None:
            raise ValueError("incomplete dividend window for candidate diagnostic")
        return {"counts":dict(counts),"state":"window_incomplete_no_yields",
                "scope":"not_a_portfolio_or_verified_no_dividend"}
    if not (counts['partitionsAtOrAboveProviderRowLimit'] or counts['failedDividendPartitions']):
        yields.update((code,0.) for code in stock_only-set(by_code)-rejected)
        # §6.1: no related event is zero; unresolved events are missing.
        # A complete, uncapped, error-free dated archive is the baseline source.
        # Independent issuer certification remains an optional strict diagnostic.
        eligible_zero_codes=set(known) if author_baseline else set(known)&set(certified_no_event)
        certified_zeros=eligible_zero_codes-set(by_code)-rejected
        yields.update((code,0.) for code in certified_zeros)
        counts["noEventZerosFromCompleteDatedBaseline" if author_baseline else "noEventZerosWithTwoAxisEvidence"]=len(certified_zeros)
    for code, events in by_code.items():
        if code in rejected:
            continue
        value=dividend_yield(pd.DataFrame(events),signal,known[code],coverage_verified=True,author_baseline=author_baseline)
        if math.isfinite(value):
            yields[code] = value
            counts["finiteYieldsFromObservedEvents"]+=1
            counts["positiveYieldsFromObservedEvents"]+=int(value>0)
        else:
            counts["conflictingNormalizedEventHistories"]+=1
    if caps is not None:
        return yields
    return {"counts":dict(counts),"state":"archived_event_issuers_only",
            "scope":"not_a_portfolio_or_verified_no_dividend"}

def archived_universe_smoke(market, path, for_candidates=False, mark="20160630", for_members=False):
    """Reuse authenticated listings and dated industry intervals, without live requests."""
    import base64, hashlib, os, math
    from collections import Counter, defaultdict
    from datetime import date
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    enc=json.loads(path.read_text())
    if (enc.get("version"),enc.get("iterations"))!=(1,600000):
        raise ValueError("unsupported metadata envelope")
    dec=lambda field:base64.b64decode(enc[field],validate=True)
    key=hashlib.pbkdf2_hmac("sha256",os.environ["WORKBENCH_DATA_KEY"].encode(),dec("salt"),600000,32)
    data=json.loads(AESGCM(key).decrypt(dec("iv"),dec("ciphertext"),None))
    signal=datetime.strptime(mark,"%Y%m%d").date()
    listing=defaultdict(set)
    industries=defaultdict(set)
    for r in data["listing"]:
        begin,end=date_or_none(r.get("list_date")),date_or_none(r.get("delist_date"))
        if r.get("ts_code") and begin and (not r.get("delist_date") or end):
            if end is None or end>=begin:
                listing[r["ts_code"]].add((begin,end))
    if len(data["industryIntervals"])!=31:
        raise ValueError("unexpected retrospective industry taxonomy")
    for industry,records in data["industryIntervals"].items():
        for r in records:
            begin,end=date_or_none(r.get("in_date")),date_or_none(r.get("out_date"))
            if (r.get("ts_code") and begin and (not r.get("out_date") or end)
                    and begin<=signal and (end is None or signal<end)):
                industries[r["ts_code"]].add(industry)
    def active(code):
        return [(lo,hi) for lo,hi in listing.get(code,()) if lo<=signal and (hi is None or signal<hi)]
    from smallcap_v2_factors import split_market
    import pandas as pd
    counts=Counter()
    token_for_interval=lambda d:d.strftime("%Y%m%d")
    eligible=set()
    for code in listing:
        if not code.endswith((".SH",".SZ")) or code[:3] in {"200","900","689"}:
            continue
        status=active(code)
        if len(status)>1:
            counts["conflictingListingIntervals"]+=1
        if len(status)==1:
            eligible.add(code)
    exact=set()
    caps={}
    for d,raw,n in market.execute("SELECT query_key,raw,rows FROM source_data WHERE endpoint='daily_basic' AND query_key<=? ORDER BY query_key DESC",(mark,)):
        payload=json.loads(raw)
        if not isinstance(payload,list) or len(payload)!=n or any(str(r.get("trade_date"))!=d for r in payload):
            raise ValueError("invalid exact-date or fallback market cap records")
        if len({r["ts_code"] for r in payload})!=n:
            raise ValueError("duplicate market cap snapshot")
        for r in payload:
            code=r["ts_code"]
            if code not in eligible or code in caps or d < token_for_interval(active(code)[0][0]):
                continue
            try:
                cap=float(r["total_mv"])*10000
            except (TypeError,ValueError):
                continue
            if math.isfinite(cap) and cap>0:
                caps[code]=cap
                if d==mark:
                    exact.add(code)
        if len(caps)==len(eligible):
            break
    counts["uniqueActiveListing"]=len(eligible)
    counts["exactDateMarketCap"]=len(exact)
    counts["priorObservedPositiveMarketCap"]=len(caps)-len(exact)
    counts["marketCapNotFoundInAvailableArchive"]=len(eligible)-len(caps)
    by_size=split_market(pd.DataFrame([{"code":code,"MC":caps.get(code)} for code in sorted(eligible)]))
    groups=by_size.size_group.value_counts()
    counts.update({name+"SizeGroup":int(n) for name,n in groups.items()})
    for code in eligible:
        n=len(industries.get(code,set()))
        if n==1:
            counts["uniqueRetrospectiveIndustryInterval"]+=1
        elif n==0:
            counts["noRetrospectiveIndustryInterval"]+=1
        else:
            counts["conflictingRetrospectiveIndustryIntervals"]+=1
    if not counts["uniqueActiveListing"] or not counts["uniqueRetrospectiveIndustryInterval"]:
        raise AssertionError("no historical metadata validated")
    if for_candidates or for_members:
        pool = (by_size if for_members else by_size.loc[by_size.size_group.eq("small")]).copy()
        pool["industry"] = [next(iter(industries[code])) if len(industries.get(code, ())) == 1 else None
                            for code in pool.code]
        return pool if for_members else pool[["code","MC","industry"]]
    return {"counts":dict(counts),"signal":mark,
            "taxonomy":"SW2021 retrospective cross-check, not certified historical industry",
            "stFilterApplied":False,"fullUniverseVerified":False,"olderMarketCapsBefore2014NotSearched":True}

def archived_residual_inputs(market, metadata, target_codes, mark="20160630", start="20130701"):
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
        xs[month]=(mkt,smb,industry,ret.where(ret.index.isin(valid_codes)))
        usable.append(month)
    score={}
    finite_input=[]
    for code in target_codes:
        h=pd.DataFrame.from_dict({month: {"R":ret.get(code,np.nan),"MKT":mkt,"SMB":smb,
                        "IND":ind.get(code,np.nan)} for month,(mkt,smb,ind,ret) in xs.items()},orient="index")
        n=int(h[["R","MKT","SMB"]].notna().all(axis=1).sum()) if not h.empty else 0
        finite_input.append(n)
        if n>=24:
            j=residual_momentum(h,t)
            if np.isfinite(j):
                score[code]=j
    if not usable or (max(finite_input,default=0)>=24 and not score):
        raise AssertionError("no residual input or estimable score")
    return score, {"archiveStart":days[0],"archiveEnd":days[-1],"explanationMonths":len(usable),
                   "firstExplanationMonth":str(min(usable)), "lastExplanationMonth":str(max(usable)),
                   "targetNames":len(target_codes),"targetsWith24Observations":sum(n>=24 for n in finite_input),
                   "finiteScores":len(score),"noAdjustmentMonthlyExclusions":int(has_gap.sum().sum()),
                   "historicalIndustryCertified":False,"archiveOnlyNotOfficialModel":True}

def archived_candidate_inputs(conn, market, dividend, metadata, execution):
    """Join original signal-day inputs; report only aggregate non-final diagnostics."""
    import math
    import pandas as pd
    from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, dynamic_weights, select

    universe = archived_universe_smoke(market, metadata, for_candidates=True)
    frame = real_financial_feature_smoke(conn, market, pool=universe)
    finite_caps = {code: mc for code, mc in zip(frame.code, frame.MC)
                   if math.isfinite(mc) and mc > 0}
    frame["D"] = frame.code.map(archived_dividend_smoke(market, dividend, caps=finite_caps))
    frame["Lraw"] = frame.code.map(archived_volatility_smoke(market, codes=set(frame.code)))
    scores, residual = archived_residual_inputs(market, metadata, set(frame.code))
    frame["Jraw"] = frame.code.map(scores)
    candidates, _, audit = candidate_scores(frame)
    if len(frame) != frame.code.nunique() or not 0 < audit["candidates"] <= len(frame):
        raise AssertionError("universe join did not produce valid diagnostic candidates")
    # A disconnected research exercise on verified inputs only, not the
    # original full universe. The PDF's fallback weights apply because the
    # rolling IC is not available for this first integrated test.
    weights, weight_audit=dynamic_weights(pd.DataFrame(columns=FIVE),"2016-06")
    if not weight_audit["fallback"]:
        raise AssertionError("missing IC unexpectedly yielded optimized weights")
    chosen=select(candidates,weights)
    diagnostic=execution_input_smoke(market,execution,orders=chosen.code)
    diagnostic.update(usesDocumentFallback=True,officialSelection=False,
                      missingResidualInTargets=int(chosen.Jraw.isna().sum()),
                      missingLowVolInTargets=int(chosen.Lraw.isna().sum()),
                      missingIndustryInTargets=int(chosen.industry.isna().sum()))
    return {"signal": "2016-06-30", "smallPool": len(frame),
            "conditionalTargetOrderChecks":diagnostic,
            "missingInputs": {k: int(frame[k].isna().sum()) for k in REQUIRED + ["Lraw", "Jraw", "industry"]},
            "conditionalDiagnostic": audit, "dividendSilenceAssumedZero": False,
            "residualDiagnostics": residual, "residualMomentumReplayed": bool(scores), "historicalIndustryCertified": False,
            "selectionExecuted": False, "returnsComputed": False}

def main(root):
    fixtures=check_selection()
    archive=root/"v2-bulk.enc"
    db=root/"audit.sqlite"
    restore(archive,db)
    market_db=root/"market.sqlite"
    restore(root/"market.enc",market_db)
    execution_db=root/"execution.sqlite"
    restore(root/"execution.enc",execution_db)
    dividend_db=root/"dividend.sqlite"
    restore(root/"dividend.enc",dividend_db)
    with sqlite3.connect(f"file:{dividend_db}?mode=ro",uri=True) as d, sqlite3.connect(f"file:{db}?mode=ro",uri=True) as c, sqlite3.connect(f"file:{market_db}?mode=ro",uri=True) as m, sqlite3.connect(f"file:{execution_db}?mode=ro",uri=True) as x:
        print(json.dumps({"offlineFinanceAudit":audit(c),"pitFinanceAudit":point_in_time_audit(c),"pitFixtures":fixtures,"realFinancialFeatureSmoke":real_financial_feature_smoke(c,m),"executionInputSmoke":execution_input_smoke(m,x),"archivedVolatilitySmoke":archived_volatility_smoke(m),"archivedDividendSmoke":archived_dividend_smoke(m,d),"archivedUniverseSmoke":archived_universe_smoke(m,root/"metadata.enc.json"),"archivedCandidateInputs":archived_candidate_inputs(c,m,d,root/"metadata.enc.json",x),"usesTushareRequests":False,
                          "fullV2Verified":False,"scope":"finance-2012-2016"}))

if __name__=="__main__":
    main(Path(sys.argv[1]))
