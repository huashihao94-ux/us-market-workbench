"""Paired point-in-time dividend evidence audit for original 2013 IC preheat."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys

import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_factors import FIVE, candidate_scores, monthly_ic
from smallcap_v2_jan2014_pilot import PREHEAT, SIGNAL
from smallcap_v2_offline_audit import archived_dividend_smoke, archived_residual_inputs, archived_universe_smoke, archived_volatility_smoke, real_financial_feature_smoke
from smallcap_v2_warmup import archive_windows, listing_payload, open_shards, positive, windows

def evidence(root):
    blob=(root/"sina-verified-dividend.enc").read_bytes()
    key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    payload=json.loads(AESGCM(key).decrypt(blob[:12],blob[12:],b"sina-verified-dividend-v1"))
    if (payload.get("source"),payload.get("treatment"),payload.get("signal"))!=("Sina","stock_only",SIGNAL):
        raise ValueError("wrong correction evidence")
    rows=frozenset(tuple(r) for r in payload["identities"])
    if len(rows)!=15 or len({r[0] for r in rows})!=15 or any(len(r)!=5 or not all(r) or not r[4]<=r[2]<=r[3]<=SIGNAL for r in rows):
        raise ValueError("invalid evidence row identity or availability")
    return rows

def eligible(rows, stamp):
    start=(pd.Timestamp(stamp)-pd.DateOffset(years=1)).strftime("%Y%m%d")
    return frozenset(r for r in rows if r[4]<=stamp and start<r[3]<=stamp)

def fixture():
    eps=("TEST","20121231","20130604","20130605","20130530")
    assert not eligible([eps],"20130604")
    assert eligible([eps],"20130605")==frozenset([eps])
    assert not eligible([eps],"20140605")

def main(root, offset):
    fixture()
    cert=evidence(root)
    meta=root/"metadata.enc.json"
    listings=listing_payload(meta)
    market=open_shards(root,"market")
    finance=open_shards(root,"finance_old","finance_new")
    div=open_shards(root,"dividend_old","dividend_new")
    calendar=windows(market)
    for j,(stamp,days) in enumerate(calendar[offset:offset+4],offset):
        signal=datetime.strptime(stamp,"%Y%m%d").date()
        available=eligible(cert,stamp)
        if not available:
            print(json.dumps({"paired2013DividendIC":{"signal":stamp,"end":days[-1],"eligibleEvents":0,
               "baseline":list(PREHEAT[j]),"corrected":list(PREHEAT[j]),"reusedUnchangedVerifiedRow":True}}),flush=True)
            continue
        pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
        df=real_financial_feature_smoke(finance,market,pool=pool,signal=signal)
        caps={code:mc for code,mc in zip(df.code,df.MC) if positive(mc)}
        results={"baseline":archived_dividend_smoke(market,div,caps=caps,signal=signal),
                 "corrected":archived_dividend_smoke(market,div,caps=caps,signal=signal,certified_stock_only=available)}
        if any(results["corrected"].get(k)!=v for k,v in results["baseline"].items()):
            raise ValueError("existing known dividend yield changed")
        df["Lraw"]=df.code.map(archived_volatility_smoke(market,codes=set(df.code),signal=stamp))
        jraw,_=archived_residual_inputs(market,meta,set(df.code),mark=stamp,
                start=(pd.Period(signal,freq="M")-36).start_time.strftime("%Y%m%d"))
        df["Jraw"]=df.code.map(jraw)
        ranks={}
        for name,y in results.items():
            df["D"]=df.code.map(y)
            ranks[name],_,_=candidate_scores(df)
        codes=set().union(*(set(q.code) for q in ranks.values()))
        since=(pd.Timestamp(signal)-pd.DateOffset(months=3)).strftime("%Y%m%d")
        yields,_=archive_windows(market,codes,days[0],days[-1],since,days)
        yields.update({r["ts_code"]:-1. for r in listings if r["ts_code"] in codes
                      and days[0]<(r.get("delist_date") or "")<=days[-1]})
        value={k:[float(x) for x in monthly_ic(q,pd.Series(yields,dtype=float))[list(FIVE)]]
               for k,q in ranks.items()}
        if not all(pd.notna(v) for row in value.values() for v in row):
            raise ValueError("nonfinite IC; can't use a partial month")
        if any(abs(a-b)>1e-7 for a,b in zip(value["baseline"],PREHEAT[j])):
            raise ValueError("paired control does not reproduce existing preheat row")
        print(json.dumps({"paired2013DividendIC":{"signal":stamp,"end":days[-1],"eligibleEvents":len(available),
            "newUsableYields":len(results["corrected"])-len(results["baseline"]),
            "baselineCandidates":len(ranks["baseline"]),"correctedCandidates":len(ranks["corrected"]),**value}}),
            flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),int(sys.argv[2]))
