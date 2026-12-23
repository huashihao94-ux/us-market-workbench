"""Guide sample reconstruction: 2026-11-30 only. No current-day roster substitutions."""
import json,sys,sqlite3,os
from pathlib import Path
from collections import defaultdict
import numpy as np
import pandas as pd
from smallcap_v2_2024_minimal_research import shard,metadata,lift,historical_listings,active_listing_start,canonical_values
from smallcap_v2_bulk_collect import restore
from size_combo_pit import Reports,disclosure_window,dividend_yields
from size_combo_core import pools,fundamental_rank,small_scores,choose

def universe_at(meta,d,caps=None):
    listing=historical_listings(meta)
    industries=defaultdict(set)
    for industry,rows in meta["industryIntervals"].items():
        for r in rows:
            if r.get("ts_code") and r.get("in_date") and r["in_date"]<=d and (not r.get("out_date") or d<r["out_date"]):
                industries[lift(r["ts_code"])].add(industry)
    out=[]
    for c in listing:
        if active_listing_start(listing,c,d) is None:continue
        ind=industries[c]
        out.append({"code":c,"industry":next(iter(ind)) if len(ind)==1 else None,
                    "MC":(caps or {}).get(c,np.nan)})
    return pd.DataFrame(out)

def latest_prices(market,meta,signal,lo):
    listing=historical_listings(meta);prior={};caps={};ret={};quotes={}
    cur=market.execute("SELECT endpoint,query_key,raw FROM raw_source_data WHERE endpoint IN ('daily','adj_factor','daily_basic') AND query_key BETWEEN ? AND ? ORDER BY query_key,endpoint",(lo,signal))
    files=defaultdict(dict)
    def process(d,parts):
        if len(parts)!=3:raise ValueError("Missing market partition "+d)
        f={r["ts_code"]:float(r["adj_factor"]) for r in parts["adj_factor"] if r.get("adj_factor") and r["adj_factor"]>0}
        p={r["ts_code"]:float(r["close"])*f[r["ts_code"]] for r in parts["daily"]
           if r.get("vol") and r["vol"]>0 and r.get("close") and r["close"]>0 and r["ts_code"] in f and active_listing_start(listing,r["ts_code"],d) is not None}
        q=canonical_values(p)
        rr={c:v/prior[c]-1 for c,v in q.items() if c in prior}
        prior.update(q);quotes[d]=q;ret[d]=rr
        cm=canonical_values({r["ts_code"]:float(r["total_mv"])*10000 for r in parts["daily_basic"]
               if r.get("total_mv") and r["total_mv"]>0 and active_listing_start(listing,r["ts_code"],d) is not None})
        caps.update(cm)
    current=None
    for ep,d,raw in cur:
        if current is not None and current!=d:
            process(current,files);files={}
        current=d;files[ep]=json.loads(raw)
    if current:process(current,files)
    if current!=signal:raise ValueError("Signal market date unavailable")
    daily=pd.DataFrame.from_dict(ret,orient="index",dtype=float)
    price=pd.DataFrame.from_dict(quotes,orient="index",dtype=float)
    return caps,daily,price

def st_set(st,day):
    if day not in st:raise ValueError("Missing historical ST observation "+day)
    return set(map(lift,st[day]))

def get_dividends(div,signal):
    low=(pd.Timestamp(signal)-pd.DateOffset(years=1)).strftime("%Y%m%d")
    rows=[];seen=set()
    for d,raw in div.execute("SELECT query_key,raw FROM source_data WHERE endpoint='dividend' AND query_key>? AND query_key<=?",(low,signal)):
        seen.add(d);rows.extend(json.loads(raw))
    expect=set(pd.date_range(pd.Timestamp(low)+pd.Timedelta(days=1),pd.Timestamp(signal)).strftime("%Y%m%d"))
    if seen!=expect:raise ValueError("Missing archived dividend partitions: "+str(len(expect-seen)))
    f=pd.DataFrame(rows)
    if not f.empty:f["ts_code"]=f.ts_code.map(lift)
    return f

def monthly_signals(meta,caps,daily,prices,reports,divs,st,signal,execution):
    uni=universe_at(meta,signal,caps)
    small,big=pools(uni);n=int((uni.code.str.endswith((".SZ",".SH"))&uni.MC.gt(0)).sum())
    # First rank caps, then apply ST, profit, quote requirements.
    period=reports.ordinary(signal)
    win=daily.loc[daily.index<=signal].tail(252)
    valid=win.notna().sum().ge(202)&win.tail(5).notna().sum().ge(1)
    volatility=win.std(ddof=1)*np.sqrt(252)
    dy=dividend_yields(divs,signal,uni.set_index("code").MC.dropna())
    def eligible(pool):
        a=pool.set_index("code").join(period,how="inner")
        a=a.loc[~a.index.isin(st_set(st,signal)) & valid.reindex(a.index,fill_value=False)]
        a["value"]=a.equity/a.MC
        a["quality"]=a.profit_ttm/((a.equity+a.prior_equity)/2)
        a["volatility"]=volatility
        a["dividend"]=dy
        return a.reset_index()
    sb,lb=eligible(small),eligible(big)
    cutoff,cur,prior=disclosure_window(signal,execution)
    peer_day=max(d for d in daily.index if d<=cutoff)
    peers=universe_at(meta,peer_day).set_index("code")
    risk=st_set(st,peer_day)
    peers=peers.loc[~peers.index.isin(risk)&peers.industry.notna()]
    # SW industry metadata uses names or index identifiers.
    excluded={"银行","非银金融","801780.SI","801790.SI","801780","801790"}
    peers=peers.loc[~peers.industry.isin(excluded)]
    changes=peers.join(reports.fundamental_changes(cutoff,cur,prior),how="inner").reset_index()
    momentum=fundamental_rank(changes)
    ranked=small_scores(sb,momentum)
    smallnames=choose(ranked)
    lb=lb.loc[lb.assets.gt(0)&lb.liabilities.ge(0)&lb.dividend.notna()].copy()
    # Price momentum exactly previous month-end vs 12 months before.
    m=pd.Timestamp(signal).to_period("M")
    def endpoint(delta):
        lim=(m-delta).end_time.strftime("%Y%m%d")
        d=max(d for d in prices.index if d<=lim)
        lower=(pd.Timestamp(d)-pd.Timedelta(days=31)).strftime("%Y%m%d")
        q=prices.loc[(prices.index>=lower)&(prices.index<=d)]
        return q.ffill().iloc[-1]
    lb["price_momentum"]=lb.code.map(endpoint(1)/endpoint(12)-1)
    counts={"universe":n,"smallCapPool":len(small),"largeCapPool":len(big),
            "smallBase":len(sb),"smallScored":len(ranked),"largeBeforeBeta":int(lb.price_momentum.notna().sum()),
            "peerCompanies":len(momentum),"peerIndustryGroups":int(changes.industry.nunique())}
    return ranked,lb,smallnames,counts

def main(root):
    signal="20261130";execution="20261201"
    mk=shard(root,"market",("2022-2026",))
    fin=shard(root,"finance",("2022-2026",));div=shard(root,"dividend",("2022-2026",))
    balance=root/"size-combo-balance.sqlite"
    restore(root/"size-combo-balance.enc",balance)
    reports=Reports(fin,sqlite3.connect(balance),lift)
    meta=metadata(root)
    caps,daily,price=latest_prices(mk,meta,signal,"20251001")
    st=json.loads((root/"st-monthends.json").read_text())
    s,l,picked,counts=monthly_signals(meta,caps,daily,price,reports,get_dividends(div,signal),st,signal,execution)
    # The guide itself publishes these specific checks; only output these and aggregate counts.
    q=s.loc[s.code.eq("000913.SZ")]
    expected=["000913","603689","002616","002479","603600","600351","603153","601518","605050","603967","000411","002758","300470","600300","601968","001218","603408","600526","603018","603214"]
    result=dict(counts,signal=signal,selected20=len(picked),authorSmallOverlap=len({x[:6] for x in picked}&set(expected)),
                authorFirstRank=(int(s.sort_values(["score","code"],ascending=[False,True]).reset_index(drop=True).index[s.sort_values(["score","code"],ascending=[False,True]).reset_index(drop=True).code.eq("000913.SZ")][0])+1 if not q.empty else None),
                qianjiang=(q[["value_score","quality_score","vol_score","dividend_score","momentum_score","score"]].iloc[0].to_dict() if not q.empty else None),
                industryKeysAreChinese=any("银行" in str(k) for k in meta["industryIntervals"]))
    print(json.dumps(result,ensure_ascii=False,allow_nan=False),flush=True)
    Path("size-combo-sample-result.json").write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
if __name__=="__main__":main(Path(sys.argv[1]).resolve())
