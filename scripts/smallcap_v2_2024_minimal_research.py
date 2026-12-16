"""Research-only 2024 replay: author-disclosed exposure, not inferred holdings."""
from collections import defaultdict
from functools import lru_cache
import base64, hashlib, json, os, sqlite3, sys
from pathlib import Path
import numpy as np
import pandas as pd
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_bulk_collect import restore
from smallcap_v2_account import FEE, Signal, replay_full_stock
import smallcap_v2_halt_fixed_roster as execution_engine
from smallcap_v2_factors import (FIVE, candidate_scores, dynamic_weights,
    explanation, monthly_ic, monthly_returns, residual_momentum, select, split_market)
from smallcap_v2_offline_audit import (archived_dividend_smoke,
    archived_volatility_smoke, real_financial_feature_smoke)
from smallcap_v2_warmup import archive_windows, positive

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

def shard(root,kind):
    db=sqlite3.connect(":memory:", uri=True)
    db.create_function("bse_codes",1,normalized,deterministic=True)
    src=[]
    failed=[]
    for i,sub in enumerate(("2017-2021","2022-2026") if kind!="execution" else ("2022-2026",)):
        name=f"{kind}-{sub}"
        dst=root/(name+".sqlite")
        restore(root/(name+".enc"),dst)
        a=f"p{i}"
        db.execute(f"ATTACH DATABASE ? AS {a}",(dst.as_uri()+"?mode=ro",))
        src.append(f"SELECT endpoint,query_key,bse_codes(raw) AS raw,rows,codes FROM {a}.source_data")
        if db.execute(f"SELECT 1 FROM {a}.sqlite_master WHERE name='failed_partitions'").fetchone():
            failed.append(f"SELECT endpoint,query_key FROM {a}.failed_partitions")
    db.execute("CREATE TEMP VIEW source_data AS "+" UNION ALL ".join(src))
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

def panel(market,meta):
    prices={}; factors={}; cap_snapshots={}; seen={}
    for ep,d,raw,n in market.execute("""SELECT endpoint,query_key,raw,rows FROM source_data
      WHERE endpoint IN ('daily','adj_factor','daily_basic') AND query_key BETWEEN '20190901' AND '20241129'
      ORDER BY query_key,endpoint"""):
        rows=keyed(raw,n,d)
        if ep=="daily":
            if d in prices: raise ValueError("duplicate daily partition")
            prices[d]={c:x["close"] for c,x in rows.items() if positive(x.get("vol")) and positive(x.get("close"))}
            for c in prices[d]:
                if c.endswith(".BJ") and d>="20211115": seen.setdefault(c,d)
        elif ep=="adj_factor":
            if d in factors: raise ValueError("duplicate adjustment partition")
            factors[d]={c:x["adj_factor"] for c,x in rows.items() if positive(x.get("adj_factor"))}
        else:
            if d in cap_snapshots: raise ValueError("duplicate capitalization partition")
            cap_snapshots[d]={c:float(x["total_mv"])*10000 for c,x in rows.items() if positive(x.get("total_mv"))}
    ds=sorted(prices)
    if not ds or ds[0]>"20190930" or any(set(ds)!=set(z) for z in (factors,cap_snapshots)):
        raise ValueError("minimum Sep 2019-2024 factor input archive is incomplete")
    caps={}; snapshots={}; adjusted=[]; gaps=[]
    grouping=pd.PeriodIndex(pd.to_datetime(ds,format="%Y%m%d"),freq="M")
    ends=dict(zip(grouping,ds))
    for d in ds:
        p,f=prices.pop(d),factors.pop(d)
        adjusted.append({c:v*f[c] for c,v in p.items() if c in f})
        gaps.append({c:True for c in p.keys()-f.keys()})
        caps.update({c:(d,v) for c,v in cap_snapshots.pop(d).items()})
        if d in ends.values(): snapshots[d]=caps.copy()
    shares=pd.DataFrame(adjusted,index=ds,dtype=float)
    prev=shares.ffill().shift(1)
    valid_gap=pd.DataFrame(gaps,index=ds).eq(True).groupby(grouping).any().reindex(columns=shares.columns,fill_value=False)
    had_base=prev.groupby(grouping).nth(0).notna()
    had_base.index=pd.PeriodIndex(pd.to_datetime(had_base.index,format="%Y%m%d"),freq="M")
    returns=monthly_returns(shares.div(prev)-1).where(had_base & ~valid_gap)
    listing=defaultdict(set)
    for x in meta["listing"]:
        c=lift(x.get("ts_code"))
        a,b=x.get("list_date"),x.get("delist_date")
        if c and present(a) and (not b or (present(b) and a<=b)):
            listing[c].add((a,b or ""))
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
            if not c.endswith((".SH",".SZ",".BJ")) or c[:3] in {"200","900","689"}: continue
            if c.endswith(".BJ") and (d<"20211115" or seen.get(c,"99999999")>d): continue
            active=[a for a,b in records if a<=d and (not b or d<b)]
            if len(active)!=1: continue
            dt,mc=snapshots[d].get(c,("",None))
            ind={i for a,b,i in industries[c] if a<=d and (not b or d<b)}
            out.append(dict(code=c,MC=mc if dt>=active[0] else None,
                            industry=next(iter(ind)) if len(ind)==1 else None))
        return split_market(pd.DataFrame(out))

    explain={}
    for m in returns.index:
        prev_d=ends.get(m-1)
        if prev_d is None: continue
        own=returns.loc[m].where(returns.loc[m]>-1)
        a,b,i=explanation(members(prev_d),own)
        if np.isfinite(a) and np.isfinite(b): explain[m]=(a,b,i,own)
    return members,explain,{c:{b for _,b in a if b} for c,a in listing.items()}

def scores(market,fin,div,members,explain,d):
    t=pd.Timestamp(d)
    pool=members(d)
    pool=pool.loc[pool.size_group.eq("small"),["code","MC","industry"]]
    rows=real_financial_feature_smoke(fin,market,pool=pool,signal=t.date())
    caps={c:v for c,v in zip(rows.code,rows.MC) if positive(v)}
    rows["D"]=rows.code.map(archived_dividend_smoke(market,div,caps=caps,signal=t.date()))
    rows["Lraw"]=rows.code.map(archived_volatility_smoke(market,codes=set(rows.code),signal=d))
    month=t.to_period("M")
    useful={m:v for m,v in explain.items() if month-35<=m<=month}
    if len(useful)!=36: raise ValueError("incomplete 36-month regression reference window")
    rs={}
    for code in rows.loc[rows.D.notna(),"code"]:
        h=pd.DataFrame.from_dict({m:(r.get(code,np.nan),a,b,i.get(code,np.nan))
                                 for m,(a,b,i,r) in useful.items()},orient="index",
                                 columns=["R","MKT","SMB","IND"])
        rs[code]=residual_momentum(h,month)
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

def monthly_nav_stats(rows,last,end):
    """Calendar-month net returns, chained from the prior month-end close."""
    annual=period_stats(rows,last,end)
    sample=[r["date"] for r in rows if last<r["date"]<=end]
    if sample!=sorted(set(sample)):
        raise ValueError("monthly NAV dates must be strictly increasing")
    ends={date[:6]:date for date in sample}
    result={}
    factor=1.
    for month,close in ends.items():
        stats=period_stats(rows,last,close)
        result[month]={"base":last,**stats}
        factor*=1.+stats["return"]
        last=close
    from math import isclose
    if not isclose(factor,1.+annual["return"],rel_tol=1e-10,abs_tol=1e-12):
        raise ValueError("monthly returns do not reconcile to annual NAV")
    return result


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

def replay_checkpoint(root):
    path=os.getenv("SMALLCAP_PRIVATE_CHECKPOINT")
    if not path:
        return None, {}
    h=hashlib.sha256()
    for p in sorted([*root.glob("*.enc"), root/"metadata.enc.json",
                     *Path("scripts").glob("smallcap_v2*")]):
        if p.is_file():
            with p.open("rb") as f:
                h.update(p.name.encode()+b"\0"+hashlib.file_digest(f,"sha256").digest())
    h.update(repr((sys.version,np.__version__,pd.__version__)).encode())
    cipher=AESGCM(hashlib.sha256(b"smallcap-resume\0"+os.environ["WORKBENCH_DATA_KEY"].encode()).digest())
    identity=h.digest()
    path=Path(path)
    try:
        raw=path.read_bytes()
        data=json.loads(cipher.decrypt(raw[:12],raw[12:],identity))
    except (OSError, ValueError, InvalidTag):
        data={}
    def save(data):
        from tempfile import NamedTemporaryFile
        nonce=os.urandom(12)
        blob=nonce+cipher.encrypt(nonce,json.dumps(data,allow_nan=False).encode(),identity)
        with NamedTemporaryFile(dir=path.parent,delete=False) as f:
            tmp=Path(f.name)
            try:
                f.write(blob); f.flush(); os.fsync(f.fileno())
                os.replace(tmp,path)
            finally:
                tmp.unlink(missing_ok=True)
    return save,data

def main(root, attribution=False):
    save,cached=(None,{}) if attribution else replay_checkpoint(root)
    market=shard(root,"market"); ex=shard(root,"execution")
    fin=shard(root,"finance"); div=shard(root,"dividend")
    groups=calendar(market)
    print(json.dumps({"reconstruction2024Phase":"calendar_validated"}),flush=True)
    members,explain,delists=panel(market,metadata(root))
    print(json.dumps({"reconstruction2024Phase":"residual_reference_precomputed",
                      "factorMonths":len(explain)}),flush=True)
    ic=pd.DataFrame(columns=FIVE,dtype=float)
    plans=[]
    months=[]
    end_month=pd.Period("2024-05" if attribution else "2024-12",freq="M")
    for m in pd.period_range("2022-10",end_month,freq="M"):
        days=groups[m.strftime("%Y%m")]; d=groups[(m-1).strftime("%Y%m")][-1]
        month_key=m.strftime("%Y%m")
        if month_key in cached:
            record=cached[month_key]
            if days[0]>START:
                plans.append(Signal(d,days[0],tuple(record["stocks"])))
                months.append(days)
            if m<end_month:
                ic.loc[m]=[float("nan") if v is None else v for v in record["ic"]]
            print(json.dumps({"reconstruction2024Signal":record["datum"],"checkpointUsed":True}),flush=True)
            continue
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
            g,_=archive_windows(market,set(ranks.code),days[0],days[-1],
                                (pd.Timestamp(d)-pd.DateOffset(months=3)).strftime("%Y%m%d"),days)
            g.update({c:-1. for c in ranks.code if any(days[0]<dd<=days[-1] for dd in delists[c])})
            ic.loc[m]=monthly_ic(ranks,pd.Series(g,dtype=float))
            datum["icNames"]=len(g)
        if save:
            cached[month_key]={"datum":datum,"stocks":list(plans[-1].stocks) if days[0]>START else [],
                               "ic":[float(x) if pd.notna(x) else None for x in ic.loc[m]] if m<end_month else []}
            save(cached)
        print(json.dumps({"reconstruction2024Signal":datum}),flush=True)
    # The existing loader uses its initial signal to form the first last-close basis.
    execution_engine.SIGNAL=START
    sessions,block=execution_engine.sessions_for_signals(market,ex,months,plans,delists,reviewed=True)
    if block:
        print(json.dumps({"reconstruction2024Blocked":block}),flush=True)
        return
    monthly,full=replay_full_stock(sessions,plans)
    if attribution:
        out=market_attribution(sessions,full,"20240430","20240531")
        print(json.dumps({"reconstruction2024MayAttribution":out}),flush=True)
        return
    base={x["execution"]:x["officialTarget"] for x in monthly}
    anchored=base.copy()
    # Documented December target and immediately preceding rebalance, not fitted to P&L.
    for s in plans:
        if s.execution[:6] in {"202312","202401"}: anchored[s.execution]=.30
    _,risk=replay_full_stock(sessions,plans,anchored)
    _,natural=replay_full_stock(sessions,plans,base)
    out={}
    for name,r in (("full",full),("dynamic",risk),("dynamicUnanchored",natural)):
        annual=period_stats(r,BASE,"20241231")
        stress=period_stats(r,BASE,STRESS)
        k="full" if name=="full" else "dynamic"
        out[name]={"annual":annual,"stress":stress,
                   "annualGapPp":100*(annual["return"]-AUTHOR[k]),
                   "stressGapPp":100*(stress["return"]-AUTHOR_STRESS[k])}
    print(json.dumps({"reconstruction2024Monthly":{name:monthly_nav_stats(r,BASE,"20241231")
        for name,r in (("full",full),("dynamic",natural))}}),flush=True)
    print(json.dumps({"reconstruction2024Result":{
       "comparison":out,"author2024DrawdownPublished":False,"formal":False,
       "seedBalanceBeforeOctober":"cash","fixedAuthorTargets":["202312","202401"],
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
