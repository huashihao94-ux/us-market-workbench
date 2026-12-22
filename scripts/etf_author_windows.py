"""Private ETF data-pack build; compatible with the 2026-12-09 AETF R2 / ETF-dash guides.
Only aggregate validation diagnostics enter public status JSON. Full metrics and
normalized prices stay in the authenticated SQLite archive. No new API or trades.
"""
from pathlib import Path
import argparse, json, math, sqlite3, datetime as dt
from collections import Counter
import numpy as np
import pandas as pd
from etf_us_classification import classify as classify_us, CLASS_ORDER, KNOWN_REAL_JUMPS

A_BASE="512890.SH"
A_REFS=[A_BASE,"510300.SH","510210.SH","159915.SZ"]
A_CLASSES=["货币","债券","黄金","其他商品","跨市场股票","港股股票","海外股票","A股红利与低波","A股其他风格","A股宽基","A股行业主题"]
A_RULES=[
 ("货币","货币、现金添益、添富快钱、理财金、日利、快线、现金宝、现金增利"),
 ("债券","债、信用债、国开、政金、利率债、短融"),
 ("黄金","黄金、上海金"),
 ("其他商品","原油、豆粕、有色金属期货、能源化工期货、商品期货、白银"),
 ("跨市场股票","沪港深、沪深港、中韩、中美"),
 ("港股股票","恒生、港股、香港"),
 ("海外股票","纳斯达克、纳指、标普500、标普美国、美国、日经、德国、法国、越南、新兴市场、全球、东南亚、沙特、巴西、日本、QDII、海外、新加坡、亚太、印度、韩国"),
 ("A股红利与低波","红利、股息、低波"),
 ("A股其他风格","价值、成长、质量、现金流、基本面、动量、多因子、等权、ESG、治理、盈利、责任"),
 ("A股宽基","沪深300、中证500、中证1000、中证2000、中证800、中证100、中证A、中证全指、深证100、深证50、深证成指、深证综指、上证50、上证180、上证综、上证指数、创业板、创50、科创50、科创100、科创200、科创综、科创板综合、科创板50、科创板100、双创50、科创创业50、全市场"),
]
A_EXCLUDE="医药、医疗、信息、半导体、电子、新能源、能源、材料、金融、消费、工业、科技、汽车、机器人、通信、创新药、证券、银行、地产、建筑、军工、国防、环保、光伏、有色、稀土、煤炭、石油、农业、化工、电力、电池、新材料、软件、计算机、旅游、食品、家电、白酒、生物、人工智能、大数据、交通、基建、公用、运输、电网、互联网、文娱、游戏、传媒、数字、机床、航天、航空、养殖、储能、制造、设备、智能、农牧渔、家用电器、集成电路、算力"
def classify_a(info):
    n=" ".join(str(info.get(k) or "") for k in ("csname","extname","index_name","fund_type")).upper()
    mgr=str(info.get("mgr_name") or info.get("management") or "").replace("基金","").upper()
    if mgr:n=n.replace(mgr,"")
    for cat, words in A_RULES:
        if cat=="黄金" and any(x in n for x in ("黄金股","黄金产业","黄金矿业")):continue
        if cat=="A股宽基" and any(x in n for x in A_EXCLUDE.split("、")):continue
        if any(x in n for x in words.split("、")):return cat
    return "A股行业主题"
def clean_a(p):
    """Return last missing/jump boundary and diagnostics, not stitched history."""
    p=np.asarray(p,dtype=float)
    good=np.isfinite(p)&(p>0)
    first=np.flatnonzero(good)
    if not len(first):return len(p),0,0
    s0=int(first[0]);gaps=np.flatnonzero(~good[s0:])+s0
    with np.errstate(divide="ignore",invalid="ignore"):
        r=p[1:]/p[:-1]-1
    jumps=np.flatnonzero(good[1:]&good[:-1]&(np.abs(r)>.35))+1
    return max(s0,int(gaps[-1])+1 if len(gaps) else 0,int(jumps[-1]) if len(jumps) else 0),len(gaps),len(jumps)
def finite(x):return math.isfinite(float(x))
def cagr_mdd(p):
    n=(p.index[-1]-p.index[0]).days
    if n<=0:return None,None
    return float((p.iloc[-1]/p.iloc[0])**(365.25/n)-1),float((p/p.cummax()-1).min())
def daily_metrics(p,b):
    r=p.pct_change(fill_method=None).iloc[1:];q=b.pct_change(fill_method=None).iloc[1:]
    if len(r)<20 or len(r)!=len(q) or r.isna().any() or q.isna().any():return None
    s=r.std(ddof=1);z=q.std(ddof=1)
    if not finite(s) or not finite(z) or s<=1e-10 or z<=1e-10:return None
    corr=r.corr(q);c,m=cagr_mdd(p)
    if c is None or not finite(corr):return None
    return [float(r.mean()/s*np.sqrt(252)),float(corr),m,c,float(s*np.sqrt(252))]
def iso(x):return str(pd.Timestamp(x).date())
def index_prices(rows,days):
    df=pd.DataFrame(rows,columns=["t","d","p"])
    if df.empty:return pd.DataFrame(index=days)
    df["d"]=pd.to_datetime(df.d);df["p"]=pd.to_numeric(df.p,errors="coerce")
    df=df[np.isfinite(df.p)&(df.p>0)]
    # Source has stable unique (ticker, date) keys, never average duplicates.
    return df.pivot(index="d",columns="t",values="p").reindex(days)
def a_build(db):
    T=db.execute("SELECT MAX(d) FROM etf_batch_dates WHERE m='A'").fetchone()[0]
    cal=[pd.Timestamp(d) for d, in db.execute("SELECT d FROM calendar WHERE m='A' ORDER BY d")]
    if not T or not cal:raise ValueError("A_no_confirmed_batch_or_calendar")
    T=pd.Timestamp(T);day=pd.DatetimeIndex([d for d in cal if d<=T])
    if day.empty or day[-1]!=T:raise ValueError("A_invalid_batch_calendar")
    cat={t:json.loads(info) for t,info in db.execute("SELECT t,info FROM catalog WHERE m='A'")}
    scope={t:i for t,i in cat.items() if str(i.get("list_date") or "")<=T.strftime("%Y%m%d")}
    px=index_prices(db.execute("""SELECT d.t,d.d,d.close*d.factor FROM daily d JOIN catalog c ON d.m=c.m AND d.t=c.t WHERE d.m='A' AND d.d<=? AND d.close>0 AND d.factor>0""",(T.strftime("%Y%m%d"),)),day)
    amount=dict(db.execute("""SELECT t,AVG(amount) FROM daily WHERE m='A' AND d>=? AND d<=? AND close>0 AND amount>=0 GROUP BY t""",((T-pd.Timedelta(days=91)).strftime("%Y%m%d"), T.strftime("%Y%m%d"))))
    clean={t:clean_a(px[t].values) for t in px}
    bs=clean.get(A_BASE,(len(day),0,0))[0]
    starts={}
    for n in [1,3,5,10]:
        i=int(day.searchsorted(T-pd.DateOffset(years=n),side="right")-1)
        if i>=bs and i>=0:starts[str(n)]=i
    if bs<len(day)-1:starts["all"]=bs
    products={};counts=Counter();benchmark={}
    for t,info in scope.items():
        s0,gaps,jumps=clean.get(t,(len(day),0,0))
        name=info.get("extname") or info.get("csname") or info.get("cname") or t
        category=classify_a(info)
        idx=str(info.get("index_code") or t)
        row=dict(name=name,fullName=info.get("cname") or name,category=category,averageAmount=round(float(amount.get(t) or 0)/1e8,6),indexCode=info.get("index_code") or None,groupKey=[idx,category,"增强" in name],s0=s0,gaps=int(gaps),jumps=int(jumps),prices=[],metrics={})
        if t in px and s0<len(day)-1 and category!="货币":
            v=px[t].iloc[s0:];row["prices"]=[round(float(n),9) for n in v/v.iloc[0]]
            for k,i in starts.items():
                if i<s0:continue
                val=daily_metrics(px[t].iloc[i:],px[A_BASE].iloc[i:])
                if val is not None:row["metrics"][k]=val;counts[k]+=1
        products[t]=row
    for t in A_REFS:benchmark[t]=list(products.get(t,{}).get("metrics",{}))
    ready="1" in benchmark[A_BASE]
    pack=dict(asof=iso(T),ruleVersion="2026-12-09 R2",bench=A_BASE,rf=0,days=[iso(d) for d in day],winIndex=starts,winStart={k:iso(day[i]) for k,i in starts.items()},etfs=products,correlationRefs=A_REFS,classes=A_CLASSES)
    status=dict(ruleVersion=pack["ruleVersion"],asof=pack["asof"],market="A",catalogProducts=len(scope),windowProducts=dict(counts),benchmarkWindows=benchmark,windowDataReady=ready,fullCalendarCompletionRequired=False,metadataWithFundType=sum(bool(i.get("fund_type")) for i in scope.values()),metadataWithManager=sum(bool(i.get("mgr_name") or i.get("management")) for i in scope.values()),defaultWindow="3",defaultWindowAvailable="3" in benchmark[A_BASE])
    return pack,status

def weekly_price(px):
    return px.ffill(limit=5).resample("W-FRI").last()
def us_metrics(p,w,spy,bil,t0,n,jump):
    d=p.loc[t0:].dropna()
    if d.empty or d.index[0]>t0+pd.Timedelta(days=10) or pd.notna(jump) and jump>=t0:return None,"start_or_jump"
    window=p.loc[t0:]
    if len(window)==0 or window.notna().mean()<.97:return None,"coverage"
    aligned=pd.concat([w,spy,bil],axis=1).loc[t0:].dropna()
    if len(aligned)<n*48:return None,"weeks"
    r,b,f=(aligned.iloc[:,i] for i in range(3));e=r-f;sd=e.std(ddof=1);corr=r.corr(b)
    if not finite(sd) or sd<=0 or not finite(corr):return None,"statistics"
    c,m=cagr_mdd(d);v=r.std(ddof=1)
    if c is None or not all(finite(x) for x in (c,m,v)):return None,"statistics"
    return [round(float(e.mean()/sd*np.sqrt(52)),3),round(float(corr),3),round(m,4),round(c,4),round(float(v*np.sqrt(52)),4)],None
def us_build(db):
    cat={t:(listed,json.loads(info)) for t,listed,info in db.execute("SELECT t,listed,info FROM catalog")}
    early_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='author_early_daily'").fetchone()
    early_meta=None
    db.execute("DROP VIEW IF EXISTS temp.author_price")
    primary_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='author_sharadar_daily'").fetchone()
    primary_meta=None
    if primary_exists:
        # The persisted source ratio uses an authenticated common raw-close anchor.
        # Do not overwrite the independent Alpaca cache or raw turnover history.
        db.execute("""CREATE TEMP VIEW author_price AS
            SELECT s.t,s.d,s.relative_price*a.adj_close AS adj_close
            FROM author_sharadar_daily s JOIN daily a ON a.t=s.t AND a.d=s.anchor_d
            WHERE a.adj_close>0
            UNION ALL
            SELECT d.t,d.d,d.adj_close FROM daily d
            WHERE NOT EXISTS(SELECT 1 FROM author_sharadar_daily s
                JOIN daily a ON a.t=s.t AND a.d=s.anchor_d
                WHERE s.t=d.t AND s.d=d.d AND a.adj_close>0)""")
        metadata=db.execute("SELECT value FROM author_sharadar_meta WHERE key='report'").fetchone()
        primary_meta=json.loads(metadata[0]) if metadata else None
    elif early_exists:
        db.execute("""CREATE TEMP VIEW author_price AS
            SELECT t,d,adj_close FROM daily
            UNION ALL
            SELECT e.t,e.d,e.relative_price*a.adj_close FROM author_early_daily e
            JOIN daily a ON a.t=e.t AND a.d=e.anchor_d
            WHERE a.adj_close>0 AND NOT EXISTS(SELECT 1 FROM daily d WHERE d.t=e.t AND d.d=e.d)""")
        meta=db.execute("SELECT value FROM author_early_meta WHERE key='report'").fetchone()
        early_meta=json.loads(meta[0]) if meta else None
    else:db.execute("CREATE TEMP VIEW author_price AS SELECT t,d,adj_close FROM daily")
    spy_rows=list(db.execute("SELECT d,adj_close FROM author_price WHERE t='SPY' AND adj_close>0 ORDER BY d"))
    if not spy_rows:raise ValueError("US_SPY_missing")
    day=pd.DatetimeIndex([pd.Timestamp(d) for d,p in spy_rows if finite(p)])
    T=day[-1];start3=T-pd.DateOffset(years=3);cut=iso(T-pd.Timedelta(days=91))
    liquidity=dict(db.execute("SELECT t,AVG(amount) FROM author_turnover WHERE d>? GROUP BY t",(cut,)))
    checked=dict(db.execute("SELECT t,day FROM author_turnover_checks"))
    # Guide uses earliest *price*, not listing date. Listing only decides collection.
    dates={t:(pd.Timestamp(f),pd.Timestamp(l),n) for t,f,l,n in db.execute("SELECT t,MIN(d),MAX(d),COUNT(*) FROM author_price WHERE adj_close>0 GROUP BY t")}
    base={"SPY","BIL","AGG"}
    scope=[t for t in cat if t in base or (t in dates and dates[t][0]<=start3 and dates[t][1]>=T-pd.Timedelta(days=5) and (liquidity.get(t) or 0)>=1e6 and checked.get(t,"")>=iso(T) and dates[t][2]>400)]
    q=",".join("?" for _ in scope)
    px=index_prices(db.execute(f"SELECT t,d,adj_close FROM author_price WHERE adj_close>0 AND t IN ({q})",scope),day)
    if not {"SPY","BIL"}.issubset(px):raise ValueError("US_SPY_or_BIL_missing")
    px=px.loc[:,px.notna().sum()>400]
    if not {"SPY","BIL"}.issubset(px):raise ValueError("US_SPY_or_BIL_insufficient")
    weekly=weekly_price(px);weekly=weekly.loc[:T+pd.Timedelta(days=6)]
    wr=weekly.pct_change(fill_method=None)
    rawr=px.pct_change(fill_method=None)
    pack=dict(asof=iso(T),bench="SPY",rf="BIL",ruleVersion="2026-12-09",weeks=[iso(d) for d in weekly.index],rfw=[round(float(x),6) for x in wr.BIL.fillna(0)],winStart={str(n):iso(T-pd.DateOffset(years=n)) for n in (3,5,10)},classes=CLASS_ORDER,etfs={},synthetic=False,warnings=["早期现金利率未接入；BIL缺失周组合现金按0回退","已扫描既有Sharadar自1990年可用记录，仅使用身份与重叠价格核验通过的早期数据" if early_meta else "尚未合入1990年以来Sharadar早期历史"],issues=[])
    if primary_meta:
        pack["warnings"][-1]="已接入Sharadar SFP复权价格主源；Alpaca补充缺失和较新日期，成交额沿用经核验的原始收盘价×成交量。"
    counts=Counter();fail=Counter();base_metrics={}
    for t in px:
        info=cat[t][1];name=str(info.get("enname") or t);category=classify_us(t,name)
        jump=pd.NaT
        if category not in {"杠杆与反向","加密货币"} and t not in KNOWN_REAL_JUMPS:
            j=rawr.index[rawr[t].abs()>.4]
            if len(j):jump=j[-1]
        metrics={}
        if (liquidity.get(t) or 0)>=1e6 and checked.get(t,"")>=iso(T):
            for n in (3,5,10):
                m,error=us_metrics(px[t],wr[t],wr.SPY,wr.BIL,T-pd.DateOffset(years=n),n,jump)
                if m is not None:metrics[str(n)]=m;counts[str(n)]+=1
                else:fail[str(n)+":"+error]+=1
        if t in base:base_metrics[t]=list(metrics)
        if not metrics:continue
        if category in {"债券","另类策略","未分类","多资产","期权策略"} and "3" in metrics and metrics["3"][4]<.02:category="现金类"
        z=weekly[t];first=z.first_valid_index();last=z.last_valid_index()
        if first is None:continue
        z=z.loc[first:last].ffill()
        if pd.notna(jump):z=z[z.index>jump+pd.Timedelta(days=7)]
        if z.empty:continue
        name_display=name.title().replace("Etf","ETF").replace("(R)","").replace("  "," ").strip()
        pack["etfs"][t]=dict(name=name_display,category=category,liquidity=round(float(liquidity[t])/1e6,2),first=iso(dates[t][0]),metrics=metrics,s0=int(weekly.index.get_loc(z.index[0])),s=[float(format(x,".6g")) for x in z/z.iloc[0]*100])
    pack["universeCount"]=len(scope);pack["zeroCashFill"]=int(wr.BIL.isna().sum())
    # AGG can be absent in front-end data if it lacks its own valid windows;
    # this only suppresses 60/40, not the other products.
    status=dict(ruleVersion=pack["ruleVersion"],market="US",asof=pack["asof"],catalogProducts=len(cat),scopeProducts=len(scope),windowProducts=dict(counts),windowRejected=dict(fail),benchmarkWindows=base_metrics,windowDataReady="5" in base_metrics.get("SPY",[]),defaultWindow="5",fullCalendarCompletionRequired=False,earliestSPYPrice=iso(day[0]),historyScopeNeeds1990Source=not bool(primary_meta or (early_meta and early_meta.get("SPYExtended"))),earlySourceAudit=early_meta,sharadarPrimaryAudit=primary_meta,recentLiquidityChecked=sum(checked.get(t,"")>=iso(T) for t in cat),classificationProducts=len(pack["etfs"]),cashFallbackWeeks=pack["zeroCashFill"])
    return pack,status

def persist(db,market,pack,status):
    # Atomic data pack. The surrounding workflow encrypts the database before upload.
    payload=json.dumps(pack,ensure_ascii=False,separators=(",",":"),allow_nan=False)
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS author_etf_snapshot(market TEXT PRIMARY KEY,asof TEXT,payload TEXT)")
        if status["windowDataReady"]:
            db.execute("INSERT OR REPLACE INTO author_etf_snapshot VALUES(?,?,?)",(market,status["asof"],payload))
    status["privatePackWritten"]=bool(status["windowDataReady"])
    status["dashboardReady"]=False  # Must pass separate real-data UI acceptance.
    return status
def main():
    p=argparse.ArgumentParser();p.add_argument("market",choices=["A","US"]);p.add_argument("db",type=Path);p.add_argument("status",type=Path);a=p.parse_args()
    report=json.loads(a.status.read_text())
    try:
        with sqlite3.connect(a.db) as db:
            pack,status=(a_build if a.market=="A" else us_build)(db)
            status=persist(db,a.market,pack,status)
    except Exception as e:
        status=dict(market=a.market,windowDataReady=False,privatePackWritten=False,dashboardReady=False,error=type(e).__name__)
        # Safe specific expected failure codes; never print quote rows.
        if isinstance(e,ValueError) and str(e).startswith(("A_","US_")):status["error"]=str(e)
    report["authorWindows"]=status
    a.status.write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False))
    print(json.dumps(status,ensure_ascii=False),flush=True)
if __name__=="__main__":main()

