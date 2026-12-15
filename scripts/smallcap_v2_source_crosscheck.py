"""Bounded by-issuer dividend contrast and first real, conditional IC panel."""
from collections import Counter
from datetime import date
from pathlib import Path
import json
import math
import os
import sqlite3
import sys
import time

import pandas as pd
from smallcap_v2_bulk_collect import restore, bulk_query, FIELDS
from smallcap_v2_offline_audit import (
    archived_universe_smoke, archived_dividend_smoke, archived_residual_inputs,
    real_financial_feature_smoke, archived_volatility_smoke, date_or_none,
)
from smallcap_v2_factors import FIVE, REQUIRED, candidate_scores, monthly_ic
from smallcap_v2_financials import dividend_yield

SIGNAL=date(2016,6,30)
START=date(2015,6,30)
ENTRY="20160701"
END="20160729"

def positive(v):
    return isinstance(v,(int,float)) and math.isfinite(v) and v>0

def per_issuer(records, code, cap):
    """Same paid database keyed by security, not proof of a separate provider."""
    if not records or len(records)>=2000 or any(row.get("ts_code")!=code for row in records):
        return "unknown_empty_capped_or_mismatched",None
    if not any((date_or_none(r.get("end_date")) or date.max)<=SIGNAL for r in records):
        return "unknown_no_issuer_history_asof",None
    normalized=[]
    for row in records:
        ex, ann, rec, pay, period=(date_or_none(row.get(k))
            for k in ("ex_date","imp_ann_date","record_date","pay_date","end_date"))
        if ex is None:
            if row.get("div_proc")=="实施" and ann and START<ann<=SIGNAL:
                return "implemented_event_date_missing",None
            continue
        if not START<ex<=SIGNAL:
            continue
        try:
            cash=float(row.get("cash_div_tax")); shares=float(row.get("base_share"))*10000
        except (TypeError,ValueError):
            return "event_terms_unusable",None
        if row.get("div_proc")!="实施" or not all((ann,rec,pay,period)) or not period<rec<=ex or not ann<=rec<=pay or ann>SIGNAL or not math.isfinite(cash) or cash<0:
            return "event_terms_unusable",None
        if cash==0:
            continue
        if not positive(shares):
            return "event_terms_unusable",None
        token=lambda d:d.strftime("%Y%m%d")
        normalized.append(dict(period=token(period),ex_date=token(ex),imp_ann_date=token(ann),
                               cash_total=cash*shares,record_date=token(rec),pay_date=token(pay)))
    if not normalized:
        return "no_cash_in_by_issuer_view",0.
    y=dividend_yield(pd.DataFrame(normalized),SIGNAL,cap,coverage_verified=True)
    return ("positive_terms_found",y) if positive(y) else ("conflicting_terms",None)

def archive_windows(market, codes):
    """Last valid quote may predate execution; omit the e-day return itself."""
    seed={}; current={}; monthly={}; gaps=set(); valid=Counter()
    price_dates=set(); adj_dates=set()
    for day,raw,fac in market.execute("""SELECT p.query_key,p.raw,a.raw FROM source_data p
      LEFT JOIN source_data a ON a.endpoint='adj_factor' AND a.query_key=p.query_key
      WHERE p.endpoint='daily' AND p.query_key BETWEEN '20140101' AND ?
      ORDER BY p.query_key""",(END,)):
        price_dates.add(day)
        if fac is not None:
            adj_dates.add(day)
        quotes={v["ts_code"]:v["close"] for v in json.loads(raw)
               if v["ts_code"] in codes and positive(v.get("vol")) and positive(v.get("close"))}
        factors={v["ts_code"]:v["adj_factor"] for v in json.loads(fac or "[]")
                 if v["ts_code"] in codes and positive(v.get("adj_factor"))}
        for code,px in quotes.items():
            if code not in factors:
                if day>=ENTRY:
                    gaps.add(code)
                continue
            val=px*factors[code]
            if day>ENTRY and code in current:
                monthly[code]=monthly.get(code,1.)*(val/current[code])
                valid[code]+=1
            current[code]=val
        if day==ENTRY:
            seed=set(current)
    july={date(2016,7,d).strftime("%Y%m%d") for d in range(1,30) if date(2016,7,d).weekday()<5}
    if not july.issubset(price_dates & adj_dates):
        raise ValueError("July adjusted-session partition missing")
    return {k:g-1 for k,g in monthly.items() if valid[k]>0 and k not in gaps and k in seed},gaps

def sample_names(names, n):
    return [names[(i*len(names))//n] for i in range(n)] if n else []

def main(root):
    for group in ("market","finance","dividend"):
        restore(root/f"{group}.enc",root/f"{group}.sqlite")
    def open_db(group):
        return sqlite3.connect(f"file:{root}/{group}.sqlite?mode=ro",uri=True)
    with open_db("market") as m,open_db("finance") as f,open_db("dividend") as d:
        meta=root/"metadata.enc.json"
        pool=archived_universe_smoke(m,meta,for_candidates=True)
        data=real_financial_feature_smoke(f,m,pool=pool)
        caps={code:mc for code,mc in zip(data.code,data.MC) if positive(mc)}
        div=archived_dividend_smoke(m,d,caps=caps)
        data["D"]=data.code.map(div)
        signal_cash_events=Counter()
        for raw, in d.execute("SELECT raw FROM source_data WHERE endpoint='dividend' AND query_key>? AND query_key<=?",("20150630","20160630")):
            for row in json.loads(raw):
                signal_cash_events[row["ts_code"]]+=1
        missing=data.loc[data.D.isna(),"code"]
        no_rows=sorted(code for code in missing if not signal_cash_events[code])
        has_rows=sorted(code for code in missing if signal_cash_events[code])
        financial=[k for k in REQUIRED if k!="D"]
        only_d=data.D.isna() & data[financial].notna().all(axis=1)
        data["Lraw"]=data.code.map(archived_volatility_smoke(m,codes=set(data.code)))
        j,_=archived_residual_inputs(m,meta,set(data.code))
        data["Jraw"]=data.code.map(j)
        candidates,_,_=candidate_scores(data)
        labels,gaps=archive_windows(m,set(candidates.code))
        # The universe diagnostic supplies a date-bound listing, so a verified
        # July delisting takes precedence over the quoted return label.
        import base64,hashlib
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        envelope=json.loads(meta.read_text())
        dec=lambda k:base64.b64decode(envelope[k],validate=True)
        key=hashlib.pbkdf2_hmac("sha256",os.environ["WORKBENCH_DATA_KEY"].encode(),dec("salt"),600000,32)
        listings=json.loads(AESGCM(key).decrypt(dec("iv"),dec("ciphertext"),None))["listing"]
        ids=set(candidates.code); delisted=set()
        for row in listings:
            if row["ts_code"] in ids and ENTRY < (row.get("delist_date") or "") <= END:
                labels[row["ts_code"]]=-1.
                delisted.add(row["ts_code"])
        y=pd.Series(labels,dtype=float)
        ic=monthly_ic(candidates,y)
        if y.size<30 or not ic.notna().any():
            raise ValueError("no candidate-level July IC")
        print(json.dumps({"julyConditionalIC":{"candidates":len(candidates),"verifiedLabelCount":len(y),
             "excludedPartialAdjustment":len(gaps-set(labels)),"delistedLabels":len(delisted),
             "availableAt":END,"values":{k:round(ic[k],6) if pd.notna(ic[k]) else None for k in FIVE},
             "officialWarmupMonthsComplete":0,"officialWarmupMonthsRequired":12,"officialRanking":False},
             "dividendMissingBreakdown":{"stocks":len(missing),"noArchivedEvent":len(no_rows),
             "archiveEventButUnusable":len(has_rows),"onlyRequiredFactorMissingDividend":int(only_d.sum())}}),flush=True)
        counts=Counter(); token=os.getenv("TUSHARE_TOKEN","").strip()
        selected=[]
        for group,names in (("archive_silent",no_rows),("archive_unusable",has_rows)):
            selected.extend((group,code) for code in sample_names(names,min(12,len(names))))
        if not token:
            print(json.dumps({"byIssuerCrosscheck":{"status":"token_unavailable","requestedCount":0}}),flush=True)
            return
        for group,code in selected:
            try:
                q=bulk_query(token,"dividend",ts_code=code,fields=FIELDS["dividend"],limit=2000,offset=0)
                state,_=per_issuer(json.loads(q.to_json(orient="records")),code,caps[code])
            except Exception:
                state="request_or_response_invalid"
            counts[group+"_"+state]+=1
            time.sleep(.55)
            if sum(v for k,v in counts.items() if k.endswith("request_or_response_invalid"))>=3:
                break
        print(json.dumps({"byIssuerCrosscheck":{"results":dict(counts),"requestedCount":sum(counts.values()),
                  "sampleBudget":len(selected),"sameProviderDifferentQueryKey":True,"formalDataModified":False}}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]))
