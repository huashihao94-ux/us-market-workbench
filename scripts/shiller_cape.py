"""Shiller CAPE: original monthly observations, separate daily-price estimate."""
import io, re, math
from datetime import datetime, timezone
import requests

URL="https://img1.wsimg.com/blobby/go/e5e77e0b-59d1-44d9-ab25-4763ac982e53/downloads/249997aa-1eef-4237-93ec-2d319f7881ab/ie_data.xls?ver=1794837439406"
YALE="https://www.econ.yale.edu/~shiller/data/ie_data.xls"

def cape_data(prices):
    import xlrd
    err=[]
    for url in (URL,YALE):
        try:
            r=requests.get(url,timeout=35,headers={"User-Agent":"Mozilla/5.0"})
            r.raise_for_status()
            book=xlrd.open_workbook(file_contents=r.content)
            sheet=book.sheet_by_name("Data")
            # Original workbook: date A, nominal monthly price B, CAPE M.
            # Verify header to avoid silently switching to the total-return CAPE.
            headers=[str(sheet.cell_value(i,12)).strip().upper() for i in range(min(15,sheet.nrows))]
            if not any("CAPE" in h or "P/E10" in h or "PE10" in h for h in headers):
                raise ValueError("CAPE column header not verified")
            rows=[]
            for i in range(sheet.nrows):
                try:
                    raw=float(sheet.cell_value(i,0));year=int(raw);month=round((raw-year)*100)
                    p=float(sheet.cell_value(i,1));v=float(sheet.cell_value(i,12))
                    if not (1881<=year<=datetime.now(timezone.utc).year and 1<=month<=12 and p>0 and 0<v<150 and math.isfinite(p)):continue
                    rows.append(dict(d=f"{year:04d}-{month:02d}-01",v=round(v,4),p=p))
                except (ValueError,TypeError,IndexError):continue
            rows=sorted({x["d"]:x for x in rows}.values(),key=lambda x:x["d"])
            if len(rows)<1500 or rows[0]["d"]>"1882-01-01":raise ValueError("Incomplete Shiller monthly history")
            top=max(rows,key=lambda x:x["v"])
            if not ("1999"<=top["d"][:4]<="2001" or top["d"]>="2025-01-01"):raise ValueError("Unexpected CAPE peak; review column")
            last=rows[-1]
            peaks=[]
            for name,start,end in (("1929 股灾前","1928-01-01","1929-12-31"),("2000 科技泡沫","1998-01-01","2001-12-31"),("2007 金融危机前","2006-01-01","2007-12-31"),("2021 高估值","2020-01-01","2022-01-01")):
                a=[x for x in rows if start<=x["d"]<=end]
                if a:peaks.append(dict(name=name,**max(a,key=lambda x:x["v"])))
            # Hold latest published month's real-earnings denominator and CPI constant.
            est=None
            if prices and prices[-1][0]>=last["d"]:
                date,close=prices[-1]
                age=(datetime.fromisoformat(date)-datetime.fromisoformat(last["d"])).days
                if 0<=age<=100:
                    est=dict(d=date,v=round(last["v"]*close/last["p"],4),baseMonth=last["d"])
            return dict(source="Robert J. Shiller, Irrational Exuberance, ie_data.xls",sourceUrl="https://shillerdata.com/",asof=last["d"],value=last["v"],history=[dict(d=x["d"],v=x["v"]) for x in rows],high=dict(d=top["d"],v=top["v"]),peaks=peaks,estimate=est)
        except Exception as e:err.append(str(e)[:140])
    raise RuntimeError("Shiller CAPE source: "+" | ".join(err))
