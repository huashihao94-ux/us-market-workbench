"""Triage dividend-only holes with independent market signals within the same vendor."""
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path
import json
import sys

import pandas as pd
from smallcap_v2_factors import REQUIRED
from smallcap_v2_offline_audit import archived_universe_smoke, archived_dividend_smoke, real_financial_feature_smoke
from smallcap_v2_warmup import open_shards, official_session_days, positive


def state(sessions, data, code):
    """Do not equate constant adjustments with proof of no cash distribution."""
    prev_raw=None
    prev_adj=None
    counts=Counter()
    for index, day in enumerate(sessions):
        q,a=data[day]
        quote=q.get(code,{})
        fac=a.get(code)
        raw,pre=quote.get("close"),quote.get("pre_close")
        observed=positive(raw) and positive(quote.get("vol"))
        if index==0 and not (observed and positive(fac)):
            counts["missingBaseline"]+=1
        elif index>0 and not (observed and positive(fac) and positive(pre)):
            counts["missingOrSuspendedSession"]+=1
        if positive(fac):
            if prev_adj is not None and not isclose(fac,prev_adj,rel_tol=1e-9,abs_tol=1e-12):
                counts["adjustmentMoves"]+=1
            prev_adj=fac
        if observed:
            if prev_raw is not None and positive(pre) and abs(pre-prev_raw)>.005:
                counts["officialPrecloseMoves"]+=1
            prev_raw=raw
    return counts


def main(root):
    m=open_shards(root,"market")
    f=open_shards(root,"finance_old","finance_new")
    d=open_shards(root,"dividend_old","dividend_new")
    s="20131231"
    first="20121231"
    stamp=pd.to_datetime(s,format="%Y%m%d").date()
    pool=archived_universe_smoke(m,root/"metadata.enc.json",mark=s,for_candidates=True)
    frame=real_financial_feature_smoke(f,m,pool=pool,signal=stamp)
    caps={c:v for c,v in zip(frame.code,frame.MC) if positive(v)}
    values=archived_dividend_smoke(m,d,caps=caps,signal=stamp)
    frame["D"]=frame.code.map(values)
    eligible=set(frame.loc[frame[[x for x in REQUIRED if x!="D"]].notna().all(axis=1),"code"])
    missing=eligible-set(values)
    controls={c for c in eligible if positive(values.get(c))}
    events=Counter()
    for day,raw,n in d.execute(
        "SELECT query_key,raw,rows FROM source_data WHERE endpoint='dividend' AND query_key>? AND query_key<=?",(first,s)):
        payload=json.loads(raw)
        if len(payload)!=n or any(x.get("ex_date")!=day for x in payload):
            raise ValueError("invalid dividend partition")
        events.update(x["ts_code"] for x in payload)
    days=[v for v in official_session_days() if first<=v<=s]
    focus=missing|controls
    obs=defaultdict(dict)
    for ep,day,raw,n in m.execute("""SELECT endpoint,query_key,raw,rows FROM source_data
      WHERE endpoint IN ('daily','adj_factor') AND query_key BETWEEN ? AND ?""",(first,s)):
        data=json.loads(raw)
        if len(data)!=n or any(x.get("trade_date")!=day for x in data):
            raise ValueError("invalid market crosscheck date")
        if ep in obs[day]:
            raise ValueError("duplicate market crosscheck partition")
        obs[day][ep]={x["ts_code"]:(x if ep=="daily" else x.get("adj_factor"))
                      for x in data if x["ts_code"] in focus}
    if set(obs)!=set(days) or any(set(v)!={"daily","adj_factor"} for v in obs.values()):
        raise ValueError("independent exchange date schedule disagrees with archive")
    data={day:(obs[day]["daily"],obs[day]["adj_factor"]) for day in days}
    verdict=Counter()
    controls_crosscheck=Counter()
    for code in sorted(focus):
        c=state(days,data,code)
        moves=c["adjustmentMoves"] or c["officialPrecloseMoves"]
        gaps=c["missingBaseline"] or c["missingOrSuspendedSession"]
        if code in controls:
            controls_crosscheck["verifiedPositiveDividendControls"]+=1
            controls_crosscheck["withObservableAdjustmentOrPriceDiscontinuity"]+=bool(moves)
            controls_crosscheck["withUnknownSessionOrBasis"]+=bool(gaps)
            continue
        if events[code]:
            verdict["observedButUnusableDividendTerms"]+=1
        elif moves:
            verdict["silentArchiveButMarketDiscontinuity"]+=1
        elif gaps:
            verdict["silentArchiveWithCoverageGap"]+=1
        else:
            verdict["silentArchiveCompleteDailyEvidenceNoDiscontinuity"]+=1
    if sum(verdict.values())!=len(missing):
        raise AssertionError("dividend audit partition did not reconcile")
    print(json.dumps({"dividendOnlySignalAudit":{"signal":s,"dailyEvidenceSessions":len(days)-1,
          "dividendOnlyHoles":len(missing),"classifications":dict(verdict),"positiveControls":dict(controls_crosscheck),
          "verifiedZeroPromotions":0,"anotherVendorVerified":False,"financialDataModified":False}}),flush=True)


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
