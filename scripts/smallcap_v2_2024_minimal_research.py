"""Research-only 2024 replay: author-disclosed exposure, not inferred holdings."""
from collections import defaultdict
from functools import lru_cache
import base64, hashlib, json, os, sqlite3, sys
from pathlib import Path
import numpy as np
import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_bulk_collect import restore
from smallcap_v2_account import FEE, Signal, replay_full_stock
import smallcap_v2_halt_fixed_roster as execution_engine
from smallcap_v2_factors import (FIVE, candidate_scores, dynamic_weights,
    explanation, monthly_ic, monthly_returns, residual_momentum, select, split_market)
from smallcap_v2_offline_audit import (archived_dividend_smoke,
    archived_volatility_smoke, real_financial_feature_smoke)
from smallcap_v2_warmup import positive

START="20230928"
BASE="20231229"
STRESS="20240207"
AUTHOR={"full":.103,"dynamic":.191}
AUTHOR_STRESS={"full":-.312,"dynamic":-.099}
CLOSURES=(("20240101","20240101"),("20240209","20240217"),
 ("20240404","20240406"),("20240501","20240505"),("20240610","20240610"),
 ("20240915","20240917"),("20241001","20241007"))
ALIASES={old+".BJ":new+".BJ" for old,new in json.loads(Path(
 "scripts/smallcap_v2_bse_official_codes.json").read_text())["pairs"]}

def lift(code):
    return ALIASES.get(code,code)

def normalized(raw):
    if ".BJ" not in raw:
        return raw
    rows=json.loads(raw)
    for row in rows:
        if "ts_code" in row:
            row["ts_code"]=lift(row["ts_code"])
    return json.dumps(rows,separators=(",",":"))

def canonical_rows(rows, stamp):
    """Canonical code wins, then raw code ascending, after raw key validation."""
    out={}
    for row in rows:
        raw=row["ts_code"]
        if row.get("trade_date")!=stamp:
            raise ValueError("wrong raw market date")
        code=lift(raw)
        priority=(raw!=code,raw)
        if code not in out or priority<out[code][0]:
            out[code]=(priority,dict(row,ts_code=code))
        elif priority==out[code][0] and dict(row,ts_code=code)!=out[code][1]:
            raise ValueError("conflicting duplicate raw quote")
    return [out[k][1] for k in sorted(out)]

@lru_cache(maxsize=4)
def paired_market_rows(prices_raw, factors_raw, stamp):
    """Join by original code/date BEFORE canonical identity deduplication."""
    def parse(payload):
        result={}
        for row in json.loads(payload):
            raw=row["ts_code"]
            if row.get("trade_date")!=stamp or raw in result:
                raise ValueError("duplicate or wrong-date raw market observation")
            result[raw]=row
        return result
    prices,factors=parse(prices_raw),parse(factors_raw)
    choices={}
    for raw,p in prices.items():
        code=lift(raw)
        a=factors.get(raw)
        # Prefer rows with an actual same-code match, then canonical code.
        rank=(a is None,raw!=code,raw)
        if code not in choices or rank<choices[code][0]:
            choices[code]=(rank,dict(p,ts_code=code),dict(a,ts_code=code) if a is not None else None)
    return ([v[1] for _,v in sorted(choices.items())],
            [v[2] for _,v in sorted(choices.items()) if v[2] is not None])

def market_payload(ep, raw, stamp, opposite):
    if ep=="daily_basic":
        return json.dumps(canonical_rows(json.loads(raw),stamp),separators=(",",":"))
    if ep in ("daily","adj_factor"):
        if opposite is None:
            raise ValueError("missing corresponding raw market partition")
        pair=paired_market_rows(raw,opposite,stamp) if ep=="daily" else paired_market_rows(opposite,raw,stamp)
        return json.dumps(pair[0 if ep=="daily" else 1],separators=(",",":"))
    return normalized(raw)

def shard(root,kind,parts=None):
    db=sqlite3.connect(":memory:", uri=True)
    db.create_function("bse_codes",1,normalized,deterministic=True)
    db.create_function("market_payload",4,market_payload,deterministic=True)
    db.create_function("payload_count",1,lambda x:len(json.loads(x)),deterministic=True)
    src=[]
    raw_src=[]
    failed=[]
    for i,sub in enumerate(parts if parts is not None else (("2017-2021","2022-2026") if kind!="execution" else ("2022-2026",))):
        name=f"{kind}-{sub}"
        dst=root/(name+".sqlite")
        restore(root/(name+".enc"),dst)
        a=f"p{i}"
        db.execute(f"ATTACH DATABASE ? AS {a}",(dst.as_uri()+"?mode=ro",))
        if kind=="market":
            # Use the raw paired partition inside the same dated shard.
            src.append(f"""SELECT x.endpoint,x.query_key,
                market_payload(x.endpoint,x.raw,x.query_key,
                    (SELECT y.raw FROM {a}.source_data y WHERE y.query_key=x.query_key
                       AND y.endpoint=CASE x.endpoint WHEN 'daily' THEN 'adj_factor' WHEN 'adj_factor' THEN 'daily' ELSE '' END)) AS raw,
                x.codes FROM {a}.source_data x""")
        else:
            src.append(f"SELECT endpoint,query_key,bse_codes(raw) AS raw,rows,codes FROM {a}.source_data")
        raw_src.append(f"SELECT endpoint,query_key,raw,rows,codes FROM {a}.source_data")
        if db.execute(f"SELECT 1 FROM {a}.sqlite_master WHERE name='failed_partitions'").fetchone():
            failed.append(f"SELECT endpoint,query_key FROM {a}.failed_partitions")
    if kind=="market":
        db.execute("CREATE TEMP VIEW paired_source AS "+" UNION ALL ".join(src))
        db.execute("CREATE TEMP VIEW source_data AS SELECT endpoint,query_key,raw,payload_count(raw) AS rows,codes FROM paired_source")
    else:
        db.execute("CREATE TEMP VIEW source_data AS "+" UNION ALL ".join(src))
    db.execute("CREATE TEMP VIEW raw_source_data AS "+" UNION ALL ".join(raw_src))
    # Absence of the retry table never certifies a missing event as zero.
    # The dividend helper also requires every dated partition and only uses explicit events.
    db.execute("CREATE TEMP VIEW failed_partitions AS "+(" UNION ALL ".join(failed) or
             "SELECT NULL AS endpoint,NULL AS query_key WHERE 0"))
    return db

def metadata(root):
    d=json.loads((root/"metadata.enc.json").read_text())
    if (d["version"],d["iterations"])!=(1,600000):
        raise ValueError("unsupported metadata format")
    b=lambda name:base64.b64decode(d[name],validate=True)
    key=hashlib.pbkdf2_hmac("sha256",os.environ["WORKBENCH_DATA_KEY"].encode(),b("salt"),600000,32)
    return json.loads(AESGCM(key).decrypt(b("iv"),b("ciphertext"),None))

def keyed(raw,n,stamp=None):
    rows=json.loads(raw)
    keys={r["ts_code"]:r for r in rows}
    if len(keys)!=n or len(rows)!=n or (stamp and any(r.get("trade_date")!=stamp for r in rows)):
        raise ValueError("duplicate or wrong-date canonical quote rows")
    return keys

def present(stamp):
    return isinstance(stamp,str) and len(stamp)==8 and stamp.isdigit()

def calendar(db):
    groups={}
    low,high="20220701","20241231"
    blocks={}
    for ep in ("daily","adj_factor","daily_basic"):
        ds=[d for d, in db.execute("SELECT query_key FROM source_data WHERE endpoint=? AND query_key BETWEEN ? AND ? ORDER BY query_key",(ep,low,high))]
        if ds!=sorted(set(ds)):
            raise ValueError("ambiguous calendar partition")
        blocks[ep]=ds
    ds=blocks["daily"]
    if not ds or any(other!=ds for other in blocks.values()):
        raise ValueError("market endpoints have different session calendars")
    exp=[d for d in pd.bdate_range("2024-01-01","2024-12-31").strftime("%Y%m%d")
         if not any(a<=d<=b for a,b in CLOSURES)]
    if [d for d in ds if d.startswith("2024")]!=exp:
        raise ValueError("2024 archive disagrees with official exchange calendar")
    for d in ds:
        groups.setdefault(d[:6],[]).append(d)
    if list(groups)!=[p.strftime("%Y%m") for p in pd.period_range("2022-07","2024-12",freq="M")]:
        raise ValueError("interrupted 2022-24 warmup window")
    return groups

def valid_daily_returns(adjusted):
    """PDF sections 2.3 and 9.1: adjacent valid positive adjusted quotes.
    Missing quotes are not zero returns. A first quote has no return.
    Later valid quotes remain usable even if the first quote was in that month.
    """
    clean=adjusted.where(np.isfinite(adjusted)&(adjusted>0))
    return (clean.div(clean.ffill().shift(1))-1).replace([np.inf,-np.inf],np.nan)


def research_ic_labels(daily, entry, end, codes, delists):
    """Section 9.1: at least one valid return strictly after execution close."""
    window=daily.loc[(daily.index>entry)&(daily.index<=end)].reindex(columns=list(codes))
    labels=(1+window).prod(min_count=1)-1
    for c in labels.index:
        if any(entry<d<=end for d in delists.get(c,())):
            labels.loc[c]=-1.
    return labels


def canonical_values(values):
    """Prefer the canonical raw code, then raw-code ascending."""
    out={}
    for raw in sorted(values,key=lambda c:(c!=lift(c),c)):
        out.setdefault(lift(raw),values[raw])
    return out

def historical_listings(meta):
    listing=defaultdict(set)
    for x in meta["listing"]:
        c=lift(x.get("ts_code"))
        a,b=x.get("list_date"),x.get("delist_date")
        if c and present(a) and (not b or (present(b) and a<=b)):
            listing[c].add((a,b or ""))
    return listing

def active_listing_start(listing, raw, day):
    """Guide §3.1: dated A-share identity only; never treat pre-listing quotes as valid."""
    c=lift(raw)
    if not c or not c.endswith((".SH",".SZ",".BJ")) or c[:3] in {"200","900","689"}:return None
    if c.endswith(".BJ") and day<"20211115":return None
    active=[a for a,b in listing.get(c,()) if a<=day and (not b or day<b)]
    return active[0] if len(active)==1 else None

def panel(market,meta,low='20190901',high='20241129',seed=None,industry_overlay=None):
    listing=historical_listings(meta)
    prices={}; factors={}; cap_snapshots={}; seen={}
    if seed:
        if seed["windowStart"]!=low:raise ValueError("prior history seed does not match window")
        seen.update({c:d for c,d in seed["bseSeen"].items() if d<low})
    for ep,d,raw,n in market.execute("""SELECT endpoint,query_key,raw,rows FROM raw_source_data
      WHERE endpoint IN ('daily','adj_factor','daily_basic') AND query_key BETWEEN ? AND ?
      ORDER BY query_key,endpoint""",(low,high)):
        rows=keyed(raw,n,d)
        if ep=="daily":
            if d in prices:raise ValueError("duplicate daily partition")
            prices[d]={c:x["close"] for c,x in rows.items() if positive(x.get("vol")) and positive(x.get("close"))}
        elif ep=="adj_factor":
            if d in factors:raise ValueError("duplicate adjustment partition")
            factors[d]={c:x["adj_factor"] for c,x in rows.items() if positive(x.get("adj_factor"))}
        else:
            if d in cap_snapshots:raise ValueError("duplicate capitalization partition")
            cap_snapshots[d]={c:float(x["total_mv"])*10000 for c,x in rows.items() if positive(x.get("total_mv"))}
    ds=sorted(prices)
    if not ds or ds[0][:6]!=low[:6] or any(set(ds)!=set(z) for z in (factors,cap_snapshots)):
        raise ValueError("factor input archive is incomplete")
    caps={c:tuple(v) for c,v in (seed or {}).get("caps",{}).items()}
    prior_basis={c:tuple(v) for c,v in (seed or {}).get("basis",{}).items()}
    initial_basis=set(prior_basis)
    if any(d>=low for d,_ in caps.values()) or any(d>=low for d,_,_ in prior_basis.values()):
        raise ValueError("look-ahead in prior history seed")
    snapshots={}; daily_records=[]; counts=defaultdict(int); observed=set()
    grouping=pd.PeriodIndex(pd.to_datetime(ds,format="%Y%m%d"),freq="M")
    ends=dict(zip(grouping,ds))
    for d in ds:
        p,f=prices.pop(d),factors.pop(d)
        # Compute once per canonical security per session, and join prices to
        # exact raw-code factors before any canonical identity deduplication.
        active={lift(c):active_listing_start(listing,c,d) for c in p}
        active_p={c:v for c,v in p.items() if active[lift(c)] is not None}
        counts["outsideHistoricalListingQuoteRowsExcluded"]+=len(p)-len(active_p)
        for c in active_p:
            if c.endswith(".BJ"):seen.setdefault(lift(c),d)
        adjusted=canonical_values({c:v*f[c] for c,v in active_p.items() if c in f})
        counts["eligibleCanonicalQuoteWithoutSameRawFactor"]+=len({lift(c) for c in active_p}-set(adjusted))
        ret={}
        for c,v in adjusted.items():
            observed.add(c);prev=prior_basis.get(c);a=active[c]
            if prev and prev[2]==a and positive(prev[1]):
                ret[c]=v/prev[1]-1
                if c in initial_basis:
                    counts["priorArchiveBasisUsed"]+=1
            initial_basis.discard(c)
            prior_basis[c]=(d,v,a)
        daily_records.append(ret)
        pcap=cap_snapshots.pop(d)
        valid_caps={c:v for c,v in pcap.items() if active_listing_start(listing,c,d) is not None}
        caps.update({c:(d,v) for c,v in canonical_values(valid_caps).items()})
        if d in ends.values():snapshots[d]=caps.copy()
    daily=pd.DataFrame(daily_records,index=ds,dtype=float).reindex(columns=sorted(observed))
    returns=monthly_returns(daily)
    counts["validMonthlyObservations"]=int(returns.notna().sum().sum())
    print(json.dumps({"strictV2MonthlyReturnAudit":dict(counts)}),flush=True)
    industries=defaultdict(list)
    for industry,rows in meta["industryIntervals"].items():
        for x in rows:
            a,b=x.get("in_date"),x.get("out_date")
            if x.get("ts_code") and present(a) and (not b or present(b)):
                industries[lift(x["ts_code"])].append((a,b or "",industry))

    @lru_cache(None)
    def members(d):
        out=[]
        for c,records in listing.items():
            a=active_listing_start(listing,c,d)
            if a is None:continue
            # BSE membership is separately gated by observed dated exchange identity.
            if c.endswith(".BJ") and seen.get(c,"99999999")>d:continue
            dt,mc=snapshots[d].get(c,("",None))
            ind={i for a0,b,i in industries[c] if a0<=d and (not b or d<b)}
            out.append(dict(code=c,MC=mc if dt>=a else None,
                            industry=next(iter(ind)) if len(ind)==1 else ((industry_overlay or {}).get((c,d)) if not ind else None)))
        return split_market(pd.DataFrame(out))

    explain={}
    for m in returns.index:
        prev_d=ends.get(m-1)
        if prev_d is None:continue
        own=returns.loc[m].where(returns.loc[m]>-1)
        a,b,i=explanation(members(prev_d),own)
        if np.isfinite(a) and np.isfinite(b):explain[m]=(a,b,i,own)
    return members,explain,{c:{b for _,b in a if b} for c,a in listing.items()},daily

def scores(market,fin,div,members,explain,d,*,daily=None,certified_dividend_codes=(),certified_stock_only=(),author_baseline=False):
    t=pd.Timestamp(d)
    pool=members(d)
    pool=pool.loc[pool.size_group.eq("small"),["code","MC","industry"]]
    rows=real_financial_feature_smoke(fin,market,pool=pool,signal=t.date())
    caps={c:v for c,v in zip(rows.code,rows.MC) if positive(v)}
    rows["D"]=rows.code.map(archived_dividend_smoke(market,div,caps=caps,signal=t.date(),certified_no_event=certified_dividend_codes,certified_stock_only=certified_stock_only,author_baseline=author_baseline))
    if daily is None:
        rows["Lraw"]=rows.code.map(archived_volatility_smoke(market,codes=set(rows.code),signal=d))
    else:
        from smallcap_v2_factors import low_vol
        window=daily.loc[daily.index<=d].tail(252).reindex(columns=list(rows.code))
        rows["Lraw"]=rows.code.map(low_vol(window))
    month=t.to_period("M")
    useful={m:v for m,v in explain.items() if month-35<=m<=month}
    if not author_baseline and len(useful)!=36: raise ValueError("incomplete 36-month regression reference window")
    # Author §8.2 allows 24/36 valid observations and §7.4 fills missing residual score with 0.5.
    rs={}
    for code in rows.loc[rows.D.notna(),"code"]:
        h=pd.DataFrame.from_dict({m:(r.get(code,np.nan),a,b,i.get(code,np.nan))
                                 for m,(a,b,i,r) in useful.items()},orient="index",
                                 columns=["R","MKT","SMB","IND"])
        rs[code]=residual_momentum(h,month) if useful else np.nan
    rows["Jraw"]=rows.code.map(rs)
    return candidate_scores(rows)

def period_stats(rows,last,end):
    base=next(r for r in rows if r["date"]==last)["nav"]
    sample=[r for r in rows if last<r["date"]<=end]
    if not sample or sample[-1]["date"]!=end:
        raise ValueError("incomplete requested comparison dates")
    peak=base; dd=0.
    for r in sample:
        peak=max(peak,r["nav"])
        dd=min(dd,r["nav"]/peak-1.)
    return {"return":sample[-1]["nav"]/base-1,"maxDrawdown":dd,
            "sessions":len(sample),"end":end}

def market_attribution(sessions,rows,start,end):
    """Reconcile benchmark portfolio P&L by exchange, including actual trade fees."""
    def bucket(code): return "BSE" if code.endswith(".BJ") else "SHSZ"
    marks={s.date:s for s in sessions}
    base=next(r["nav"] for r in rows if r["date"]==start)
    parts={b:{"markPnl":0.,"fees":0.,"netContribution":0.} for b in ("BSE","SHSZ")}
    for before,after in zip(rows,rows[1:]):
        d=after["date"]
        if not start<d<=end: continue
        session=marks[d]
        bt,at=before["holdings"],after["holdings"]
        mark_gain=fee=0.
        for c in bt.keys()|at.keys():
            h=bt.get(c,0.)
            opening_mark=0. if c in session.delistings else h*session.marks[c].gross_return
            pnl=opening_mark-h
            charge=FEE*abs(at.get(c,0.)-opening_mark)
            b=parts[bucket(c)]
            b["markPnl"]+=pnl/base
            b["fees"]+=charge/base
            b["netContribution"]+=(pnl-charge)/base
            mark_gain+=pnl
            fee+=charge
        if not np.isclose(fee,after["fees"],atol=1e-10,rtol=1e-9):
            raise ValueError("asset-group fees do not reconcile to replay ledger")
        if not np.isclose(mark_gain-fee,after["nav"]-before["nav"],atol=1e-10,rtol=1e-9):
            raise ValueError("asset-group P&L does not reconcile to daily NAV")
    result=period_stats(rows,start,end)
    if not np.isclose(sum(x["netContribution"] for x in parts.values()),result["return"],atol=1e-10):
        raise ValueError("asset-group May contributions do not sum to return")
    return {"period":result,"byMarket":parts}

def factor_probe(ranks,w):
    """One-factor ranking counterfactual; not a second backtest or causal P&L."""
    def bse(x): return int(x.code.str.endswith(".BJ").sum())
    chosen=select(ranks,w)
    baseline=set(chosen.code)
    terms=pd.DataFrame(ranks[FIVE].to_numpy()*(5*w/6),index=ranks.index,columns=FIVE)
    terms["industrySize"]=ranks.S/6
    points=terms.sum(axis=1)
    def classify(col):
        a=ranks.assign(diagnosticScore=points-terms[col]).sort_values(
            ["diagnosticScore","code"],ascending=[False,True]).head(20)
        return {"bseCount":bse(a),"replacements":len(set(a.code)-baseline)}
    return {"bseSelected":bse(chosen),"dropOneFactor":{k:classify(k) for k in terms},
            "signalFinalWeights":dict(zip(FIVE,5*w/6)),"industrySizeWeight":1/6}

def main(root, attribution=False):
    market=shard(root,"market"); ex=shard(root,"execution")
    fin=shard(root,"finance"); div=shard(root,"dividend")
    groups=calendar(market)
    print(json.dumps({"reconstruction2024Phase":"calendar_validated"}),flush=True)
    members,explain,delists,daily=panel(market,metadata(root))
    print(json.dumps({"reconstruction2024Phase":"residual_reference_precomputed",
                      "factorMonths":len(explain)}),flush=True)
    ic=pd.DataFrame(columns=FIVE,dtype=float)
    plans=[]
    months=[]
    end_month=pd.Period("2024-05" if attribution else "2024-12",freq="M")
    for m in pd.period_range("2022-10",end_month,freq="M"):
        days=groups[m.strftime("%Y%m")]; d=groups[(m-1).strftime("%Y%m")][-1]
        ranks,_,audit=scores(market,fin,div,members,explain,d)
        datum={"holdingMonth":m.strftime("%Y%m"),"signal":d,"candidates":len(ranks),
               "bseCandidates":int(ranks.code.str.endswith(".BJ").sum())}
        if days[0]>START:
            w,info=dynamic_weights(ic,m-1)
            plans.append(Signal(d,days[0],tuple(select(ranks,w).code)))
            months.append(days)
            datum.update({"bseSelected":sum(x.endswith(".BJ") for x in plans[-1].stocks),
                          "allTwelveICRows":int(ic.reindex(pd.period_range(m-12,m-1,freq="M")).dropna().shape[0])})
        if attribution and m==end_month:
            print(json.dumps({"reconstruction2024MaySelection":factor_probe(ranks,w)}),flush=True)
        if m<end_month:
            if not set(days).issubset(daily.index):
                raise ValueError("IC window not covered by daily adjusted-price panel")
            g=research_ic_labels(daily,days[0],days[-1],ranks.code,delists)
            ic.loc[m]=monthly_ic(ranks,g)
            datum["icNames"]=int(g.notna().sum())
        print(json.dumps({"reconstruction2024Signal":datum}),flush=True)
    # The existing loader uses its initial signal to form the first last-close basis.
    execution_engine.SIGNAL=START
    sessions,block=execution_engine.sessions_for_signals(market,ex,months,plans,delists,reviewed=True)
    if block:
        print(json.dumps({"reconstruction2024Blocked":block}),flush=True)
        raise SystemExit(1)
    monthly,full=replay_full_stock(sessions,plans)
    if attribution:
        out=market_attribution(sessions,full,"20240430","20240531")
        print(json.dumps({"reconstruction2024MayAttribution":out}),flush=True)
        return
    base={x["execution"]:x["officialTarget"] for x in monthly}
    # Official formula only. Do not impose an observed author's exposure.
    _,natural=replay_full_stock(sessions,plans,base)
    out={}
    for name,r in (("full",full),("dynamic",natural)):
        annual=period_stats(r,BASE,"20241231")
        stress=period_stats(r,BASE,STRESS)
        k="full" if name=="full" else "dynamic"
        out[name]={"annual":annual,"stress":stress,
                   "annualGapPp":100*(annual["return"]-AUTHOR[k]),
                   "stressGapPp":100*(stress["return"]-AUTHOR_STRESS[k])}
    print(json.dumps({"reconstruction2024Result":{
       "comparison":out,"author2024DrawdownPublished":False,"formal":False,
       "seedBalanceBeforeOctober":"cash","fixedAuthorTargets":[],
       "priorHoldingsAndIndustryVintagesNotAuthorVerified":True,"stockNamesNotPublished":True}}),flush=True)

if __name__=="__main__":
    try:
        main(Path(sys.argv[1]).resolve(), attribution="--may-attribution" in sys.argv[2:])
    except ValueError as e:
        # Aggregate diagnostics only; never put licensed issuer records in logs.
        import re
        msg=str(e)
        if msg.startswith("Unverified valuation"):
            msg="unverified execution or mark on "+(re.search(r"\d{8}",msg).group() if re.search(r"\d{8}",msg) else "unknown date")
        print(json.dumps({"reconstruction2024Blocked":{"reason":msg if len(msg)<120 else "unverified input"}}),flush=True)
        raise SystemExit(1)
