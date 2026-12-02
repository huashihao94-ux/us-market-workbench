"""Compute PDF five-market sentiment and EMA20 from authenticated SQLite + PIT metadata.
Uses PDF v1.0.1 formulas; the proxy constituent histories are explicitly simulated.
No missing prices, industry labels or historical sessions are invented.
"""
import argparse,base64,collections,hashlib,json,math,os,sqlite3
from pathlib import Path
import numpy as np
import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pdf_members import simulate_memberships,self_test
from tushare_data_center import board,datefmt

NAMES={"all_a":"全A（沪深）","chinext":"创业板整体","star":"科创板整体","chinext100":"创业板指成分（模拟、自建）","star50":"科创50成分（模拟、自建）"}
SIZES={"chinext100":100,"star50":50}
def decode(path,password):
    e=json.loads(Path(path).read_text()); b=base64.b64decode
    key=hashlib.pbkdf2_hmac("sha256",password.encode(),b(e["salt"]),e["iterations"],32)
    return json.loads(AESGCM(key).decrypt(b(e["iv"]),b(e["ciphertext"]),None))
def valid(v):return isinstance(v,(int,float)) and math.isfinite(v) and v>0
def rows(db):
    for day,raw in db.execute("SELECT d,rows FROM daily ORDER BY d"):
        data=json.loads(raw)
        yield day,{r["ts_code"]:r for r in data if board(r["ts_code"])}
def percentile(values):
    return (pd.Series(values,dtype=float).rank(method="average",pct=True)*100).tolist()
def sentiment(raw):
    out=[]
    if not raw:return out
    ranks=[percentile([r[k] for r in raw]) for k in ("x1","x2","x3")]
    for i,r in enumerate(raw):out.append(dict(r,score=sum(x[i] for x in ranks)/3))
    return out
def bias_series(raw,start):
    import bisect
    ema=None; sorted_values=[]; out=[]
    for i,(d,p,n) in enumerate(raw):
        ema=p if ema is None else (2*p+19*ema)/21
        if i<19 or d<start:continue
        value=100*math.log(p/ema)
        l=bisect.bisect_left(sorted_values,value); h=bisect.bisect_right(sorted_values,value)
        sorted_values.insert(h,value)
        ma200=np.mean([x[1] for x in raw[i-199:i+1]]) if i>=199 else None
        high=max(x[1] for x in raw[i-249:i+1]) if i>=249 else None
        out.append(dict(date=datefmt(d),n=n,bias=value,percentile=100*(l+h+2)/2/len(sorted_values),ma200=100*(p/ma200-1) if ma200 else None,drawdown=100*(p/high-1) if high else None))
    return out
def simulate(db,days,meta):
    listings={x["ts_code"]:x.get("list_date") for x in meta["listing"]}
    rec=[]
    for day,cur in rows(db):
        if day<"20190101":continue
        for c,r in cur.items():
            if board(c) not in ("chinext","star"):continue
            rec.append((day,c,listings.get(c),bool(r["is_st"]),r.get("mcap"),r.get("amount")))
    p=pd.DataFrame(rec,columns=["date","code","listed","st","cap","amount"])
    p["date"]=pd.to_datetime(p.date,format="%Y%m%d");p["listed"]=pd.to_datetime(p.listed,format="%Y%m%d",errors="coerce")
    p["cap"]=pd.to_numeric(p.cap,errors="coerce");p["amount"]=pd.to_numeric(p.amount,errors="coerce")*1000
    return {k:simulate_memberships(p,k,pd.to_datetime(days,format="%Y%m%d")) for k in SIZES}
def compute(db,meta,expected):
    days=[x[0] for x in db.execute("SELECT d FROM daily ORDER BY d")]
    if days!=expected:raise ValueError("SQLite sessions do not match independently retrieved calendar")
    snapshots=simulate(db,days,meta)
    events={k:{s["date"]:s["codes"] for s in a} for k,a in snapshots.items()}
    intervals=collections.defaultdict(set)
    for group in meta["industryIntervals"].values():
        for r in group:
            c=r.get("ts_code");start=r.get("in_date");end=r.get("out_date")
            if c and start and r.get("l1_name"):intervals[c].add((str(start),str(end or "99999999"),str(r["l1_name"])))
    def industry(c,day):
        found={n for a,b,n in intervals[c] if a<=day<b}
        return next(iter(found)) if len(found)==1 else None
    raw=collections.defaultdict(list);prices=collections.defaultdict(list);ref=collections.defaultdict(lambda:1000.)
    wins={};counts=collections.Counter();prev={};previous_members={};units={};broken={};coverage=[]
    for day,cur in rows(db):
        # Membership rebalance uses previous actual market-session close and cap.
        for k,ev in events.items():
            if day not in ev:continue
            codes=ev[day];previous_members[k]=set(codes)
            if k in broken:continue
            if any(c not in prev or not valid(prev[c].get("mcap")) or not valid(prev[c].get("adj_close")) for c in codes):
                broken[k]={"date":datefmt(day),"reason":"missing prior close or cap at rebalance"};continue
            total=sum(prev[c]["mcap"] for c in codes)
            units[k]={c:ref[k]*prev[c]["mcap"]/total/prev[c]["adj_close"] for c in codes}
        # Fixed units between rebalance nodes. No reweighting for missing quotes.
        for k,u in units.items():
            if k in broken:continue
            missing=[c for c in u if c not in cur or not valid(cur[c].get("adj_close"))]
            if missing:
                broken[k]={"date":datefmt(day),"reason":"missing held constituent price","count":len(missing)};continue
            ref[k]=sum(q*cur[c]["adj_close"] for c,q in u.items())
            prices[k].append((day,ref[k],len(u)))
        ag=collections.defaultdict(lambda:[0,0,0,0,0.])
        weighted=collections.defaultdict(lambda:[0.,0.,0])
        known=eligible=0
        for c,r in cur.items():
            old=prev.get(c)
            if not old or r.get("is_st") or not valid(r.get("adj_close")) or not valid(old.get("adj_close")):continue
            ret=r["adj_close"]/old["adj_close"]-1
            if not math.isfinite(ret):continue
            if valid(r.get("pre_close")) and valid(r.get("close")) and abs(ret-(r["close"]/r["pre_close"]-1))>.01:raise ValueError("Adjusted price cross-check failed "+day+" "+c)
            b=board(c); keys=["all_a"]+([b] if b in ("chinext","star") else [])
            w=wins.setdefault(c,collections.deque(maxlen=20));w.append((r["adj_close"],ret))
            mature=len(w)==20
            if mature:
                p=[x[0] for x in w];x1=int(p[-1]>=max(p))-int(p[-1]<=min(p));x2=int(p[-1]>sum(p)/20);x3=sum(x[1]>0 for x in w)/20
            sk=keys+[k for k,cs in previous_members.items() if mature and c in cs]
            for k in sk:
                a=ag[k];a[0]+=1
                if mature:a[1]+=1;a[2]+=x1;a[3]+=x2;a[4]+=x3
            if valid(r.get("mcap")):
                counts[c]+=1
                if counts[c]>=120 and valid(old.get("mcap")):
                    eligible+=1;label=industry(c,day)
                    if label:known+=1
                    pk=keys+(["industry:"+label] if label else [])
                    for k in pk:
                        weight=1. if k=="all_a" else old["mcap"]
                        a=weighted[k];a[0]+=weight*ret;a[1]+=weight;a[2]+=1
        for k,a in ag.items():
            if day>="20220101" and a[1]:raw[k].append(dict(date=datefmt(day),n=a[0],valid20=a[1],x1=a[2],x2=a[3],x3=round(a[4]/a[1],12)))
        for k,a in weighted.items():
            if k in broken:continue
            if a[1]>0:ref[k]*=1+a[0]/a[1];prices[k].append((day,ref[k],a[2]))
        for k in list(prices):
            if k not in SIZES and k not in weighted and k not in broken and prices[k]:broken[k]={"date":datefmt(day),"reason":"no eligible basket observations"}
        if eligible:coverage.append((day,known,eligible))
        prev=cur
    latest=datefmt(days[-1]); S={k:sentiment(raw[k]) for k in NAMES if raw[k]}
    B={}
    for k,seq in prices.items():
        if k in broken:continue
        series=bias_series(seq,"20210101" if k in SIZES else "20180101")
        if series and series[-1]["date"]==latest:B[k]=dict(name=NAMES.get(k,k.removeprefix("industry:")),type="industry" if k.startswith("industry:") else "market",rows=series)
    missing=[k for k in NAMES if not S.get(k) or S[k][-1]["date"]!=latest or k not in B]
    low=[k for k,n in SIZES.items() if not S.get(k) or S[k][-1]["valid20"]<.9*n]
    total_known=sum(x[1] for x in coverage);total_eligible=sum(x[2] for x in coverage)
    industries=[x["rows"][-1]["bias"] for k,x in B.items() if k.startswith("industry:")]
    audit=dict(sessions=len(days),asOf=latest,simulatedMemberships=True,memberSnapshots={k:len(v) for k,v in snapshots.items()},missingMarkets=missing,lowConstituentCoverage=low,brokenBaskets=broken,industryCoverage=total_known/total_eligible if total_eligible else 0,industryLatestCoverage=coverage[-1][1]/coverage[-1][2] if coverage else 0,industrySeries=len(industries),industryMedian=float(np.median(industries)) if industries else None,industryBelowEMA20=sum(v<0 for v in industries),fullPDFVerified=False)
    audit["fullPDFVerified"]=not missing and not low and not broken and audit["industryCoverage"]==1 and bool(industries)
    return S,B,audit
def self_check():
    self_test()
    assert percentile([10,20,20,40])==[25.,62.5,62.5,100.]
    assert abs(bias_series([(str(20180101+i),100.,1) for i in range(20)],"20180101")[0]["bias"])<1e-12
    print("PDF display-rank and EMA20 checks passed")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true");a=p.parse_args()
    if a.self_test:self_check()
