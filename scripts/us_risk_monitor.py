"""Public macro/risk metrics. Prices are daily price-index closes, not total return."""
import csv, io, math, statistics as st
from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests

def fred_series(code, minimum=252):
    r=requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",params={"id":code},timeout=35)
    r.raise_for_status()
    out={}
    for row in csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))):
        try:
            d=(row.get("observation_date") or row.get("DATE") or "").strip()
            datetime.strptime(d,"%Y-%m-%d")
            v=float(row[code])
            if math.isfinite(v):out[d]=v
        except (KeyError,ValueError,TypeError):continue
    if len(out)<minimum:raise ValueError(code+" insufficient observations")
    return sorted(out.items())

def vix_series():
    try:
        r=requests.get("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",timeout=35)
        r.raise_for_status();out={}
        today=datetime.now(ZoneInfo("America/New_York"))
        cutoff=today.date() if today.hour>=17 else today.date()-timedelta(days=1)
        for row in csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))):
            try:
                d=datetime.strptime(row["DATE"],"%m/%d/%Y").date()
                v=float(row["CLOSE"])
                if d<=cutoff and v>0 and math.isfinite(v):out[d.isoformat()]=v
            except (ValueError,KeyError,TypeError):continue
        if len(out)<252:raise ValueError("Cboe incomplete")
        if (today.date()-datetime.fromisoformat(max(out)).date()).days>7:raise ValueError("Cboe stale")
        return sorted(out.items()),"Cboe VIX historical daily closes"
    except Exception:
        return fred_series("VIXCLS"),"FRED VIXCLS (Cboe)"

def percentile(rows):
    v=rows[-1][1];a=[x[1] for x in rows]
    return round(100*(sum(x<v for x in a)+(sum(x==v for x in a)+1)/2)/len(a),2)

def peak(rows,maximum=True):
    d,v=(max if maximum else min)(rows,key=lambda p:p[1])
    return {"date":d,"value":round(v,4)}

def packed(rows):
    return [{"d":d,"v":round(v,4)} for d,v in rows]

def risk_series(rows,rf):
    # Prior-observation risk-free rate; never use future observations.
    dates=[x[0] for x in rf];daily=[];out=[]
    for i in range(1,len(rows)):
        d,p=rows[i];prev_d,prev_p=rows[i-1]
        j=bisect_left(dates,prev_d)-1
        if j<0 or (datetime.fromisoformat(prev_d)-datetime.fromisoformat(dates[j])).days>10:
            daily=[];continue
        excess=p/prev_p-1-rf[j][1]/100/252
        daily.append(excess)
        if len(daily)>252:daily.pop(0)
        if len(daily)==252:
            sd=st.stdev(daily)
            if sd>0:out.append((d,math.sqrt(252)*st.mean(daily)/sd))
    if not out:raise ValueError("No 252-day Sharpe history")
    return out

EVENTS=[("2000 科技泡沫","2000-03-01","2002-10-31"),("2008 金融危机","2007-10-01","2009-03-31"),("2018 紧缩回撤","2018-09-01","2018-12-31"),("2020 疫情冲击","2020-02-01","2020-04-30"),("2022 加息熊市","2022-01-01","2022-10-31"),("2025 回撤","2025-02-01","2025-04-30")]

def episodes(rows,prices):
    results=[]
    for name,start,end in EVENTS:
        p=[x for x in prices if start<=x[0]<=end];a=[x for x in rows if start<=x[0]<=end]
        if not p or not a or prices[0][0]>start or rows[0][0]>start or prices[-1][0]<end:continue
        high=0.;dd=0.;low_date=None
        for d,v in p:
            high=max(high,v)
            cur=100*(v/high-1)
            if cur<dd:dd=cur;low_date=d
        top=peak(a);bottom=peak(a,False)
        results.append(dict(name=name,start=start,end=end,high=top,low=bottom,drawdown=round(dd,2),drawdownDate=low_date))
    return results

def monitor(histories,prior=None):
    result={"updatedAt":datetime.now(timezone.utc).isoformat(),"errors":[],"sharpe":{}}
    prior=prior or {}
    def safe(key,fn):
        try:result[key]=fn()
        except Exception as e:
            result["errors"].append(key+": "+str(e)[:160])
            if prior.get(key):result[key]={**prior[key],"stale":True}
    def treasury():
        a=fred_series("DGS10");v=a[-1][1];cutoff=(datetime.fromisoformat(a[-1][0])-timedelta(days=3653)).date().isoformat()
        recent=[x for x in a if x[0]>=cutoff]
        return dict(asof=a[-1][0],value=v,high=peak(a),high10=peak(recent),percentile=percentile(a),percentile10=percentile(recent),history=packed(a),source="Federal Reserve H.15 / FRED DGS10",events=episodes(a,histories.get("sp500",[])))
    def volatility():
        a,source=vix_series();a=[x for x in a if x[1]>0];b=a[-252:];v=a[-1][1]
        return dict(asof=a[-1][0],value=v,change=round(v-a[-2][1],2),mean5=round(st.mean(x[1] for x in a[-5:]),2),mean20=round(st.mean(x[1] for x in a[-20:]),2),percentile=percentile(b),high=peak(a),last30=next((d for d,x in reversed(a) if x>=30),None),history=packed(a[-90:]),source=source)
    safe("treasury",treasury);safe("vix",volatility)
    # Government/central-bank series only; licensed ICE OAS is not redistributed.
    def macro(code, source, frequency):
        a=fred_series(code)
        return dict(asof=a[-1][0],value=a[-1][1],history=packed(a),
                    percentile=percentile(a),source=source,frequency=frequency)
    safe("real10",lambda:macro("DFII10","Federal Reserve H.15 / FRED DFII10","daily"))
    safe("breakeven10",lambda:macro("T10YIE","FRED T10YIE (inflation compensation, not pure expectations)","daily"))
    safe("nfci",lambda:macro("NFCI","Federal Reserve Bank of Chicago / FRED NFCI","weekly"))
    safe("curve2y",lambda:macro("T10Y2Y","FRED T10Y2Y","daily"))
    safe("curve3m",lambda:macro("T10Y3M","FRED T10Y3M","daily"))
    safe("treasury2y",lambda:macro("DGS2","Federal Reserve H.15 / FRED DGS2","daily"))
    def curve5y2y():
        # Only subtract yields from the same observation date; never forward-fill.
        short=result.get("treasury2y",{})
        if not short or short.get("stale"):
            raise ValueError("Fresh DGS2 required")
        a=fred_series("DGS5")
        b={x["d"]:x["v"] for x in short["history"]}
        rows=[(d,round(v-b[d],4)) for d,v in a if d in b]
        if not rows or rows[-1][0]!=a[-1][0] or rows[-1][0]!=short["asof"]:
            raise ValueError("DGS5/DGS2 latest observation dates differ")
        return dict(asof=rows[-1][0],value=rows[-1][1],history=packed(rows),
                    percentile=percentile(rows),source="Federal Reserve H.15 / FRED DGS5 minus DGS2",frequency="daily")
    safe("curve5y2y",curve5y2y)
    try:rf=fred_series("DGS3MO")
    except Exception as e:
        result["errors"].append("risk-free: "+str(e)[:160]);rf=[]
    for k in ("sp500","nasdaq"):
        try:
            a=risk_series(histories[k],rf)
            result["sharpe"][k]=dict(asof=a[-1][0],value=round(a[-1][1],4),high=peak(a),low=peak(a,False),percentile=percentile(a),history=packed(a),events=episodes(a,histories[k]),source="Daily price-index close + FRED DGS3MO; 252-day rolling annualized excess return")
        except Exception as e:
            result["errors"].append("sharpe "+k+": "+str(e)[:160])
            if prior.get("sharpe",{}).get(k):result["sharpe"][k]={**prior["sharpe"][k],"stale":True}
    return result
