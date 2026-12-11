"""TSM dated issuer financials, Taiwan-IFRS basis, converted to USD and ADS.
Native data remain attached for audit. A later report requires new verified
issuer tables; never substitute IASB 20-F numbers into Taiwan-IFRS YTD EPS.
"""
from datetime import datetime,timezone,timedelta
import csv,io
import requests

ANNUAL="https://www.sec.gov/Archives/edgar/data/1046179/000104617926000024/a2025q4consolidatedreport-.htm"
QUARTER="https://www.sec.gov/Archives/edgar/data/1046179/000104617926000801/a2026q3consolidatedreport-.htm"
OLD="https://investor.tsmc.com/static/annualReports/2023/english/index.html"
FX="https://fred.stlouisfed.org/series/DEXTAUS"
ADS_SOURCE="https://www.sec.gov/Archives/edgar/data/1046179/000162828026025362/tsm-20251231.htm"
# All monetary entries below are NT$ thousands; EPS is NT$ per ordinary share.
YEARS={
2025:dict(revenue=3809054272,netIncome=1717882627,eps=66.25,cfo=2274975625,capex=1272410529,depreciation=679683958+8412412,opIncome=1936091677,pretaxIncome=2041662840,incomeTax=326266060,equity=5419595994,debt=856227503+39834496+136925710),
2024:dict(revenue=2894307699,netIncome=1173267703,eps=45.25,cfo=1826177068,capex=956006536,depreciation=653610486+9186149,opIncome=1322053050,pretaxIncome=1405838635,incomeTax=233406876,equity=4288545167,debt=926604506+31824386+59857879),
2023:dict(revenue=2161735841,netIncome=838497664,eps=32.34),
2022:dict(revenue=2263891292,netIncome=1016530249,eps=39.20),
2021:dict(revenue=1587415000,netIncome=596540013,eps=23.01),
}
QUARTER_BALANCE=dict(equity=6997901424,cash=3621893991,liabilities=3009660084,currentAssets=5084925495,debt=770315125+48065708+213198411)
ORDINARY_SHARES=25932365000
# Nine-month 2026 and comparable 2025, same Taiwan-IFRS basis.
TTM_NATIVE=66.25+78.75-46.75
Q3_END="2026-09-30"
ANNUAL_END="2025-12-31"
def get_fx(day):
    cutoff=datetime.fromisoformat(day).date()
    start=(cutoff-timedelta(days=12)).isoformat()
    candidates=[]
    try:
        r=requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",params={"id":"DEXTAUS","cosd":start,"coed":day},timeout=15)
        r.raise_for_status()
        for row in csv.DictReader(io.StringIO(r.text)):
            d=row.get("observation_date") or row.get("DATE")
            try:
                rate=float(row["DEXTAUS"])
                if d<=day and 20<rate<45:candidates.append((d,rate))
            except (ValueError,TypeError,KeyError):continue
    except Exception:pass
    # Independently checked FRED release 2026-12-08. Bounded dated fallback.
    if "2026-12-04"<=day:candidates.append(("2026-12-04",33.02))
    if not candidates:return None
    d,v=max(candidates)
    if (cutoff-datetime.fromisoformat(d).date()).days>10:return None
    return d,v

def apply(rec,fx=None):
    # Do not overwrite any future independently verified TSM issuer dataset.
    prev=rec.get("financialMeta",{}).get("fields",{})
    if prev.get("ttmEPS",{}).get("end","")>Q3_END:return rec
    date=rec.get("priceDate")
    fx=fx if fx is not None else get_fx(date) if date else None
    for k in set(rec.get("_secFields",[]))|{"eps","ttmEPS","roe","revenue","netIncome","cfo","capex","fcf","depreciation","opIncome","ebitda","cash","equity","liabilities","currentAssets","debt","dividend","annualHistory","roic","shares","marketCap","fx"}:
        rec.pop(k,None)
    fields={}
    native={str(y):dict(row) for y,row in YEARS.items()}
    for y,row in native.items():
        if "cfo" in row:row["fcf"]=row["cfo"]-row["capex"]
        if "opIncome" in row:row["ebitda"]=row["opIncome"]+row["depreciation"]
    roe=YEARS[2025]["netIncome"]/((YEARS[2025]["equity"]+YEARS[2024]["equity"])/2)*100
    rec.update(ticker="TSM",reportCurrency="TWD",displayCurrency="unavailable",ordinaryShares=ORDINARY_SHARES,adsRatio=5,
               shares=ORDINARY_SHARES/5/1e8,roe=round(roe,2),nativeTWD={"unit":"TWD thousands; EPS TWD/ordinary share","annual":native,"balance":QUARTER_BALANCE,"ttmEPS":TTM_NATIVE,"latestQuarter":Q3_END,"quarterRevenue":1494243284,"quarterNetIncome":763064422,"quarterEPS":29.43,"ytdRevenue":3898726974,"ytdNetIncome":2042106112,"ytdEPS":78.75})
    fields["shares"]={"end":Q3_END,"tag":"TSM_ADS_EQUIVALENT","source":QUARTER,"note":"期末普通股总数 / 5，全部股本的ADS等价数，不是实际流通ADS数","ratioSource":ADS_SOURCE}
    fields["roe"]={"end":ANNUAL_END,"source":ANNUAL,"note":"归母净利润/期初期末平均归母权益"}
    if fx:
        fxdate,rate=fx
        def conv(k,v):return round(v*5/rate,5) if k in ("eps","ttmEPS") else round(v/100000/rate,5)
        for k,v in native["2025"].items():
            if k in ("equity","debt","pretaxIncome","incomeTax"):continue
            rec[k]=conv(k,v)
            fields[k]={"start":"2025-01-01","end":ANNUAL_END,"source":ANNUAL,"note":"台湾IFRS；按有日期汇率统一折算"}
        fields["capex"]["note"]="现金流表购置不动产厂房设备的实际现金支出，未减政府补助"
        fields["fcf"]["note"]="同年度经营现金流减购置厂房设备现金支出"
        for k,v in QUARTER_BALANCE.items():
            rec[k]=conv(k,v)
            fields[k]={"end":Q3_END,"source":QUARTER,"note":"台湾IFRS季度余额；债务为债券及银行贷款，不含租赁"}
        rec["ttmEPS"]=conv("ttmEPS",TTM_NATIVE)
        fields["ttmEPS"]={"end":Q3_END,"source":QUARTER,"annualSource":ANNUAL,"method":"(66.25+78.75-46.75) TWD/普通股 ×5 ÷有日期TWD/USD汇率，近似TTM USD/ADS","periods":["2025-12-31","2026-09-30","2025-09-30"]}
        hist={}
        for y,row in native.items():
            for k,v in row.items():
                hist.setdefault(k,[]).append({"end":y+"-12-31","start":y+"-01-01","value":conv(k,v),"source":ANNUAL if int(y)>=2024 else OLD})
        rec["annualHistory"]=hist
        rec["displayCurrency"]="USD"
        rec["fx"]={"date":fxdate,"TWDperUSD":rate,"source":FX,"method":"最近可得汇率统一折算，非财报原始美元数；历史同比保留台币增长口径"}
        rec.pop("fxError",None)
    else:rec["fxError"]="无10天以内可验证TWD/USD汇率；保留原始台币财务，不填美元字段"
    rec["financialMeta"]={"cik":1046179,"updatedAt":datetime.now(timezone.utc).isoformat(),"source":"TSMC Taiwan-IFRS consolidated statements (SEC 6-K)","fields":fields,"basis":"2025完整财年、2026Q3余额、TTM EPS；原币台币，ADS 1:5；资料为有日期核验快照，后续财报需重新核验"}
    rec["meta"]=rec["financialMeta"]
    rec["_secFields"]=list(fields)+["annualHistory","reportCurrency","nativeTWD","ordinaryShares","adsRatio"]
    rec.pop("financialError",None)
    return rec

if __name__=="__main__":
    r=apply({"priceDate":"2026-12-09"},("2026-12-04",33.02))
    assert abs(r["shares"]-51.86473)<1e-8
    assert abs(r["ttmEPS"]-98.25*5/33.02)<1e-5
    assert len(r["annualHistory"]["eps"])==5
    assert abs(r["fcf"]-(r["cfo"]-r["capex"]))<2e-5
    assert r["financialMeta"]["fields"]["shares"]["tag"]=="TSM_ADS_EQUIVALENT"
    print("PASS TSM native currency, ADS equivalent shares, annual period and TTM EPS")
