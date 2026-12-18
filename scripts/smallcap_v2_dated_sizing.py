from datetime import date
from math import isfinite, isclose, floor

def build(pair, run, job, proof, pin):
    sig, eff = map(date.fromisoformat,(pair["signal"],pair["effective"]))
    if eff <= sig or eff.month == sig.month or (eff-sig).days > 15:
        raise ValueError("calendar pair")
    if (run["id"],run["head_sha"],run["path"],job["id"],job["run_id"]) != (*pin,pin[0]) or run["conclusion"]!="success" or job["conclusion"]!="success":
        raise ValueError("source provenance")
    if any(date.fromisoformat(proof[k])!=sig for k in ("signal","lastReturnClose")) or date.fromisoformat(proof["firstReturnClose"])>=sig or proof["sessions"]!=60 or proof["postSection32FullChainRecomputed"] is not True or proof["bothCheckpointNAVsMatch"] is not True or proof["productionChanged"] is not False:
        raise ValueError("unverified sizing")
    v,t=proof["annualizedVolatility"],proof["target"]
    if type(v) not in (float,int) or type(t) not in (float,int) or not isfinite(v) or v<=0 or not isclose(t,floor(min(1,max(.2,.15/v))*10+.5)/10):
        raise ValueError("invalid sizing")
    return dict(mode="author_v2_monthly_sizing_proof",signal=sig.isoformat(),execution=eff.isoformat(),sourceRun=run["id"],sourceJob=job["id"],sourceSha=run["head_sha"],sessions=60,vol=v,targetPercent=round(t*100))
