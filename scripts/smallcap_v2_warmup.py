"""Restore and run the canonical 2013 warm-up schedule without publishing holdings."""
from collections import Counter
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_bulk_collect import restore
from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, monthly_ic
from smallcap_v2_offline_audit import (
    archived_dividend_smoke, archived_residual_inputs, archived_universe_smoke,
    archived_volatility_smoke, real_financial_feature_smoke,
)
from smallcap_v2_source_crosscheck import positive

def archive_windows(market, codes, entry, end, start, sessions):
    """Last valid quote may predate execution; omit the e-day return itself."""
    seed={}; current={}; monthly={}; gaps=set(); valid=Counter()
    price_dates=set(); adj_dates=set()
    for day,raw,fac in market.execute("""SELECT p.query_key,p.raw,a.raw FROM source_data p
      LEFT JOIN source_data a ON a.endpoint='adj_factor' AND a.query_key=p.query_key
      WHERE p.endpoint='daily' AND p.query_key BETWEEN ? AND ?
      ORDER BY p.query_key""",(start,end)):
        price_dates.add(day)
        if fac is not None:
            adj_dates.add(day)
        quotes={v["ts_code"]:v["close"] for v in json.loads(raw)
               if v["ts_code"] in codes and positive(v.get("vol")) and positive(v.get("close"))}
        factors={v["ts_code"]:v["adj_factor"] for v in json.loads(fac or "[]")
                 if v["ts_code"] in codes and positive(v.get("adj_factor"))}
        for code,px in quotes.items():
            if code not in factors:
                if day>=entry:
                    gaps.add(code)
                continue
            val=px*factors[code]
            if day>entry and code in current:
                monthly[code]=monthly.get(code,1.)*(val/current[code])
                valid[code]+=1
            current[code]=val
        if day==entry:
            seed=set(current)
    expected=set(sessions)
    if not expected or not expected.issubset(price_dates & adj_dates):
        raise ValueError("label-month adjusted-session partition missing")
    return {k:g-1 for k,g in monthly.items() if valid[k]>0 and k not in gaps and k in seed},gaps




def open_shards(root, *names):
    c = sqlite3.connect(":memory:", uri=True)
    sources = []
    for i, name in enumerate(names):
        dst = root / f"{name}.sqlite"
        restore(root / f"{name}.enc", dst)
        alias = f"shard{i}"
        c.execute(f"ATTACH DATABASE ? AS {alias}", (dst.as_uri()+"?mode=ro",))
        sources.append(alias)
    for table in ("source_data", "failed_partitions"):
        c.execute(f"CREATE TEMP VIEW {table} AS " + " UNION ALL ".join(
            f"SELECT * FROM {alias}.{table}" for alias in sources
        ))
    return c


def listing_payload(meta):
    enc=json.loads(meta.read_text())
    if (enc.get("version"),enc.get("iterations"))!=(1,600000):
        raise ValueError("unsupported metadata envelope")
    dec=lambda k:base64.b64decode(enc[k],validate=True)
    key=hashlib.pbkdf2_hmac("sha256",os.environ["WORKBENCH_DATA_KEY"].encode(),dec("salt"),600000,32)
    return json.loads(AESGCM(key).decrypt(dec("iv"),dec("ciphertext"),None))["listing"]


# SSE 2013 holiday notice:
# https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20150912_3988635.shtml
SSE_2013_CLOSED=(
    ("20130101","20130103"),("20130209","20130215"),("20130404","20130406"),
    ("20130429","20130501"),("20130610","20130612"),("20130919","20130921"),
    ("20131001","20131007"),
)

def official_session_days():
    weekdays=pd.bdate_range("2012-12-01","2013-12-31").strftime("%Y%m%d")
    return [day for day in weekdays if not any(a<=day<=b for a,b in SSE_2013_CLOSED)]


def windows(market):
    by_endpoint={}
    for ep in ("daily","daily_basic","adj_factor"):
        rows=[day for day, in market.execute(
            "SELECT query_key FROM source_data WHERE endpoint=? AND query_key BETWEEN '20121201' AND '20131231' ORDER BY query_key",
            (ep,))]
        if not rows or rows!=sorted(set(rows)):
            raise ValueError("duplicate or absent calendar rows")
        by_endpoint[ep]=rows
    days=by_endpoint["daily"]
    if any(days!=v for v in by_endpoint.values()):
        raise ValueError("archived session calendars disagree")
    if days!=official_session_days():
        raise ValueError("archived sessions do not match exchange calendar")
    groups={str(p).replace("-",""):[] for p in pd.period_range("2012-12","2013-12",freq="M")}
    for day in days:
        groups[day[:6]].append(day)
    if any(len(v)<12 for v in groups.values()):
        raise ValueError("possibly incomplete month in warm-up archive")
    months=list(groups.values())
    return [(first[-1],second) for first,second in zip(months,months[1:])]


def main(root, count=1, offset=0):
    if not 0<=offset<12 or not 1<=count<=12-offset:
        raise ValueError("requested warm-up subset falls outside 2013")
    meta=root/"metadata.enc.json"
    listings=listing_payload(meta)
    market=open_shards(root,"market")
    finance=open_shards(root,"finance_old","finance_new")
    dividend=open_shards(root,"dividend_old","dividend_new")
    schedule=windows(market)
    print(json.dumps({"warmupActualSessions":[[s,d[0],d[-1],len(d)] for s,d in schedule],
                      "scope":"three archived endpoints matched official exchange holiday schedule"}),flush=True)
    calculated=0
    for stamp, days in schedule[offset:offset+count]:
        signal=pd.to_datetime(stamp,format="%Y%m%d").date()
        entry,end=days[0],days[-1]
        pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
        data=real_financial_feature_smoke(finance,market,pool=pool,signal=signal)
        caps={code:mc for code,mc in zip(data.code,data.MC) if positive(mc)}
        data["D"]=data.code.map(archived_dividend_smoke(market,dividend,caps=caps,signal=signal))
        required=[key for key in REQUIRED if key!="D"]
        only_d=int((data.D.isna() & data[required].notna().all(axis=1)).sum())
        data["Lraw"]=data.code.map(archived_volatility_smoke(market,codes=set(data.code),signal=stamp))
        residual_start=(pd.Period(signal,freq="M")-36).start_time.strftime("%Y%m%d")
        j,j_audit=archived_residual_inputs(market,meta,set(data.code),mark=stamp,start=residual_start)
        data["Jraw"]=data.code.map(j)
        candidates,_,_=candidate_scores(data)
        ids=set(candidates.code)
        label_start=(pd.Timestamp(signal)-pd.DateOffset(months=3)).strftime("%Y%m%d")
        labels,gaps=archive_windows(market,ids,entry,end,label_start,days)
        delisted=set()
        for row in listings:
            code=row["ts_code"]
            if code in ids and entry < (row.get("delist_date") or "") <= end:
                delisted.add(code)
                labels[code]=-1.
        ic=monthly_ic(candidates,pd.Series(labels,dtype=float))
        ready=len(labels)>=30 and ic.notna().all()
        calculated+=int(ready)
        print(json.dumps({"conditional2013Warmup":{
            "signal":stamp,"executionClose":entry,"labelAvailableAfter":end,
            "archivedSessions":len(days),"smallUniverse":len(pool),"candidates":len(ids),
            "onlyRequiredFactorMissingDividend":only_d,
            "missingDividend":int(data.D.isna().sum()),"finiteJ":j_audit["finiteScores"],
            "labelCount":len(labels),"delistedLabels":len(delisted),
            "excludedAdjustmentGap":len(gaps-set(labels)),
            "values":{k:round(ic[k],8) if pd.notna(ic[k]) else None for k in FIVE},
            "fiveIcComputed":bool(ready),"formalAcceptance":False
        }}),flush=True)
    print(json.dumps({"warmupRunSummary":{"requestedMonths":count,"calendarOffset":offset,
             "conditionalFiveFactorRowsComputed":calculated,"requiredMonths":12,"formalAcceptedMonths":0}}),flush=True)
    if calculated!=count:
        raise ValueError("not all requested months computed five IC values")


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),int(sys.argv[2]) if len(sys.argv)>2 else 1,
         int(sys.argv[3]) if len(sys.argv)>3 else 0)
