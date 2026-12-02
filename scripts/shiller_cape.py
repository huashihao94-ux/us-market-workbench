"""Monthly US market valuation history, with separate daily-price estimates.
DataHub's CSV is a documented, open-data transformation of Robert Shiller's workbook.
Historical US composite index precedes the modern S&P 500.
"""
import csv,io,math
from datetime import datetime,timezone
import requests
URL="https://datahub.io/core/s-and-p-500/_r/-/data/data.csv"

def cape_data(prices):
    response=requests.get(URL,timeout=40,headers={"User-Agent":"Mozilla/5.0"})
    response.raise_for_status()
    reader=csv.DictReader(io.StringIO(response.text.lstrip("\ufeff")))
    if not {"Date","SP500","Earnings","PE10"}.issubset(reader.fieldnames or []):
        raise ValueError("Shiller CSV columns missing")
    groups={"cape":[],"trailingPE":[]}
    today=datetime.now(timezone.utc).date()
    for r in reader:
        try:
            date=datetime.strptime(r["Date"],"%Y-%m-%d").date()
            p=float(r["SP500"])
            if date>today or not math.isfinite(p) or p<=0:continue
        except (ValueError,TypeError,KeyError):continue
        for key,col in (("cape","PE10"),("trailingPE","Earnings")):
            try:
                v=float(r[col])
                if not math.isfinite(v) or v<=0:continue
                if key=="trailingPE":v=p/v
                if not math.isfinite(v):continue
                groups[key].append(dict(d=date.isoformat(),v=round(v,5),p=p))
            except (ValueError,TypeError,KeyError):continue
    def pack(key):
        rows=sorted({x["d"]:x for x in groups[key]}.values(),key=lambda x:x["d"])
        if len(rows)<1500 or rows[0]["d"]>"1882-01-01":raise ValueError("Incomplete history "+key)
        last=rows[-1];high=max(rows,key=lambda x:x["v"])
        peaks=[]
        for name,start,end in (("1929 股灾前","1928-01-01","1929-12-31"),("2000 科技泡沫","1998-01-01","2001-12-31"),("2007 金融危机前","2006-01-01","2007-12-31"),("2009 盈利衰退","2008-01-01","2009-12-31"),("2021 高估值","2020-01-01","2022-01-01")):
            a=[x for x in rows if start<=x["d"]<=end]
            if a:peaks.append(dict(name=name,**max(a,key=lambda x:x["v"])))
        estimate=None
        if prices and prices[-1][0]>=last["d"]:
            date,close=prices[-1]
            age=(datetime.fromisoformat(date)-datetime.fromisoformat(last["d"])).days
            if 0<=age<=100 and close>0:
                estimate=dict(d=date,v=round(last["v"]*close/last["p"],4),baseMonth=last["d"])
        return dict(source="Robert Shiller monthly data via DataHub",sourceUrl="https://datahub.io/core/s-and-p-500",asof=last["d"],value=last["v"],history=[dict(d=x["d"],v=x["v"]) for x in rows],high=dict(d=high["d"],v=high["v"]),peaks=peaks,estimate=estimate)
    cape=pack("cape")
    cape["trailingPE"]=pack("trailingPE")
    return cape
