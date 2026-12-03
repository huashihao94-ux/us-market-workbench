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
from tushare_data_center import board,datefmt,query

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
class VerifiedBasketPrices:
    """Repair only needed constituent marks, not market-wide return observations.
    Missing quotes require actual historical bars or documented full-day suspension.
    Never carry a mark over a changed/unknown adjustment factor.
    """
    def __init__(self,token):
        self.token=token
        self.cache={}
        self.counts=collections.Counter()
    def get(self,code,day,last):
        key=(code,day)
        if key in self.cache:return self.cache[key]
        result=None
        try:
            if not self.token:raise ValueError("No authorized token")
            bars=query(self.token,"daily",ts_code=code,trade_date=day,fields="ts_code,trade_date,close")
            fac=query(self.token,"adj_factor",ts_code=code,trade_date=day,fields="ts_code,trade_date,adj_factor")
            factors=fac[(fac.ts_code==code)&(fac.trade_date.astype(str)==day)]
            if len(factors)!=1 or not valid(float(factors.iloc[0].adj_factor)):raise ValueError("Missing exact adjustment factor")
            factor=float(factors.iloc[0].adj_factor)
            if len(bars)==1 and str(bars.iloc[0].ts_code)==code and str(bars.iloc[0].trade_date)==day and valid(float(bars.iloc[0].close)):
                result=dict(adj_close=float(bars.iloc[0].close)*factor,adj_factor=factor,close=float(bars.iloc[0].close))
                self.counts["recoveredActualBars"]+=1
            elif bars.empty and last and valid(last.get("adj_close")) and valid(last.get("adj_factor")) and math.isclose(last["adj_factor"],factor,rel_tol=1e-10):
                sus=query(self.token,"suspend_d",ts_code=code,trade_date=day,fields="ts_code,trade_date,suspend_type,suspend_timing")
                sus=sus[(sus.ts_code==code)&(sus.trade_date.astype(str)==day)]
                full=sus[sus.suspend_type.eq("S") & (sus.suspend_timing.isna()|sus.suspend_timing.astype(str).str.strip().eq(""))]
                if len(full) and not sus.suspend_type.eq("R").any():
                    result=dict(adj_close=last["adj_close"],adj_factor=factor,close=last.get("close"))
                    self.counts["verifiedSuspensionMarks"]+=1
            if result:
                basic=query(self.token,"daily_basic",ts_code=code,trade_date=day,fields="ts_code,trade_date,total_mv")
                if len(basic)==1 and str(basic.iloc[0].ts_code)==code and str(basic.iloc[0].trade_date)==day and valid(float(basic.iloc[0].total_mv)):
                    result["mcap"]=float(basic.iloc[0].total_mv)*10000
                elif code=="688536.SH" and day=="20230609" and bars.empty:
                    # Official company notice 2023-023 and subsequent notice 2023-081:
                    # suspended 2023-05-29 through 2023-06-09, resumed 2023-06-12.
                    # 2023 annual report and 2023-09-15 notice 2023-047 corroborate
                    # pre-issuance share count; equity structure records show
                    # 120,195,477 shares from 2023-01-04 through 2023-09-21.
                    # https://epaper.cs.com.cn/zgzqb/html/2023-12/28/nw.D110000zgzqb_20231228_3-B101.htm
                    # https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=9922901&stockid=688536
                    # https://stock.qianzhan.com/hs/gubenjiegou_688536.SH.html
                    # Require independent historical daily_basic share confirmation;
                    # no current shares or future price are used.
                    prior=query(self.token,"daily_basic",ts_code=code,trade_date="20230526",fields="ts_code,trade_date,close,total_share,total_mv")
                    if len(prior)==1 and str(prior.iloc[0].ts_code)==code and str(prior.iloc[0].trade_date)=="20230526" and valid(result.get("close")) and math.isclose(float(prior.iloc[0].total_share)*10000,120195477,abs_tol=1,rel_tol=0) and math.isclose(float(prior.iloc[0].close),result["close"],abs_tol=0.0001,rel_tol=0):
                        result["mcap"]=result["close"]*120195477
                        self.counts["verifiedSuspensionMarketCap"]+=1
        except Exception as exc:
            self.counts["lookupFailures"]+=1
            print("BASKET_PRICE_LOOKUP_FAILED",code,day,type(exc).__name__,str(exc).replace(self.token or "<missing>","[REDACTED]")[:180],flush=True)
        self.cache[key]=result
        return result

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
    # The 2026-12-03 per-stock retry returned no additional intervals for
    # 1,144 uncovered securities. Use the compiler's own historical event file.
    # Only supplement missing dates, never override unambiguous Tushare labels.
    import io,re,bisect
    import requests
    industry_lookup=collections.Counter()
    taxonomy={r["l1_name"] for group in meta["industryIntervals"].values() for r in group if r.get("l1_name")}
    official_events={}
    source_url="https://www.swsresearch.com/swindex/pdf/SwClass2021/StockClassifyUse_stock.xls"
    def code6(v):
        t=str(v).strip()
        if re.fullmatch(r"[0-9]{1,6}(?:\\.0)?",t):return t.split(".")[0].zfill(6)
        return None
    def date8(v):
        if pd.isna(v):return None
        t=str(v).strip().removesuffix(".0")
        if re.fullmatch(r"[0-9]{8}",t):
            dt=pd.to_datetime(t,format="%Y%m%d",errors="coerce")
        else:
            dt=pd.to_datetime(v,errors="coerce") if not isinstance(v,(float,int)) else pd.to_datetime(v,unit="D",origin="1899-12-30",errors="coerce")
        return None if pd.isna(dt) else dt.strftime("%Y%m%d")
    token=os.environ.get("TUSHARE_TOKEN","")
    try:
        mappings={}
        for version in ("SW2014","SW2021"):
            l1=query(token,"index_classify",level="L1",src=version)
            l3=query(token,"index_classify",level="L3",src=version)
            prefix={code6(r.industry_code)[:2]:r.industry_name for r in l1.itertuples() if code6(r.industry_code)}
            mappings[version]={code6(r.industry_code):prefix.get(code6(r.industry_code)[:2]) for r in l3.itertuples() if code6(r.industry_code)}
        # User-uploaded official 2021 archive, locally inspected:
        # 11,803 dated events, 5,161 stocks, latest update 2022-09-29.
        # Never trust an unverified TLS response unless the entire downloaded
        # archive matches the exact SHA256 of the supplied original.
        import tempfile,subprocess,shutil
        archive_url="https://www.swsresearch.com/swindex/pdf/SwClass2021/SwClass.rar"
        expected_archive="7cf486a6e6de70b2d014f5b17c4dff8afeb0eebb6731dcbacb3de8b2700b70a7"
        expected_history="15979d9cf8a3b83ccc8dadc967de52f35e667b4f4da5e4e4e3dd5a8bb1f17402"
        expected_mapping="923492f4bcf3c7056904385a0769e4dda561904a29ecd9243f942680cef68c81"
        archive_path=Path("data/swclass/SwClass.rar")
        if archive_path.exists():
            archive=archive_path.read_bytes()
        else:
            try:
                response=requests.get(archive_url,headers={"User-Agent":"Mozilla/5.0"},timeout=(15,60))
                response.raise_for_status()
            except requests.exceptions.SSLError:
                # Only this public static file, no credentials or private data;
                # exact pinned digest is mandatory before parsing.
                response=requests.get(archive_url,headers={"User-Agent":"Mozilla/5.0"},timeout=(15,60),verify=False)
                response.raise_for_status()
            archive=response.content
        if hashlib.sha256(archive).hexdigest()!=expected_archive:
            raise ValueError("Downloaded archive does not match locally verified user-supplied original")
        with tempfile.TemporaryDirectory() as td:
            p=Path(td);(p/"SwClass.rar").write_bytes(archive)
            exe=shutil.which("7z") or shutil.which("7zz")
            if not exe:raise ValueError("RAR extractor unavailable")
            subprocess.run([exe,"e","-y","-o"+td,str(p/"SwClass.rar"),"StockClassifyUse_stock.xls","SwClassCode_2021.xls"],check=True,capture_output=True,timeout=30)
            history=(p/"StockClassifyUse_stock.xls").read_bytes()
            codes=(p/"SwClassCode_2021.xls").read_bytes()
        if hashlib.sha256(history).hexdigest()!=expected_history or hashlib.sha256(codes).hexdigest()!=expected_mapping:
            raise ValueError("Archive member digests differ from user-supplied originals")
        workbook=pd.read_excel(io.BytesIO(history),dtype=object)
        dictionary=pd.read_excel(io.BytesIO(codes),dtype=object)
        dictionary.columns=[str(c).strip() for c in dictionary.columns]
        official_map={code6(r["行业代码"]):str(r["一级行业名称"]).strip() for r in dictionary.to_dict("records") if code6(r["行业代码"])}
        if len(workbook)!=11803 or len(official_map)!=511 or len(set(official_map.values()))!=31:
            raise ValueError("Uploaded official archive row counts do not match local inspection")
        mappings["SW2021"]={k:v for k,v in official_map.items()}
        industry_lookup["officialArchiveVerified"]=True
        industry_lookup["officialArchiveSHA256"]=expected_archive
        workbook.columns=[str(c).strip() for c in workbook.columns]
        required={"股票代码","计入日期","行业代码"}
        if not required.issubset(workbook.columns) or len(workbook)<5000:raise ValueError("Unexpected official industry file schema or incomplete file")
        raw_events=collections.defaultdict(lambda:collections.defaultdict(set))
        updates=[]
        for row in workbook.to_dict("records"):
            c=code6(row["股票代码"]);d=date8(row["计入日期"]);ic=code6(row["行业代码"])
            if not c or not d:continue
            raw_events[c][d].add(ic)
            upd=date8(row.get("更新日期"))
            if upd:updates.append(upd)
            updates.append(d)
        cutoff=min(expected[-1],max(updates))
        for c,ev in raw_events.items():
            starts=sorted(ev)
            official_events[c]=(starts,ev)
        industry_lookup["officialRows"]=len(workbook)
        industry_lookup["officialStocks"]=len(official_events)
        industry_lookup["officialSourceCutoff"]=cutoff
        print("OFFICIAL_SW_SOURCE",len(workbook),len(official_events),cutoff,flush=True)
    except Exception as exc:
        official_events={}
        industry_lookup["officialSourceFailure"]=type(exc).__name__
        print("OFFICIAL_SW_SOURCE_FAILED",type(exc).__name__,str(exc)[:220],flush=True)
    def archived_industry(c,day):
        found={n for a,b,n in intervals[c] if a<=day<b}
        if len(found)==1:return next(iter(found))
        if found or not official_events:return None
        item=official_events.get(c.split(".")[0])
        if not item or day>cutoff:return None
        starts,ev=item;i=bisect.bisect_right(starts,day)-1
        if i<0:return None
        codes=ev[starts[i]]
        if len(codes)!=1:return None
        ic=next(iter(codes))
        if ic is None:return None
        old=mappings["SW2014"].get(ic);new=mappings["SW2021"].get(ic)
        # Before the 2021 taxonomy release, only bridge exact codes with the
        # same first-level label in both versions. Do not guess split sectors.
        # After release, require a valid 2021 code and a dated 2021-era event.
        if day<"20210730":
            label=new if new and old==new else None
        else:
            label=new if starts[i]>="20210730" or (new and old==new) else None
        if label not in taxonomy:return None
        # Reject cases where any overlapping verified Tushare segment conflicts
        # with the proposed event interval.
        end=starts[i+1] if i+1<len(starts) else "99999999"
        if any(a<end and b>starts[i] and n!=label for a,b,n in intervals[c]):return None
        industry_lookup["officialFilledObservations"]+=1
        return label
    targeted={}
    def industry(c,day):
        found={n for a,b,n in intervals[c] if a<=day<b}
        if found:
            return next(iter(found)) if len(found)==1 else None
        label=archived_industry(c,day)
        if label or not token or os.environ.get("WORKBENCH_SKIP_INDUSTRY_RETRY")=="1":
            return label
        if c not in targeted:
            targeted[c]=set()
            industry_lookup["targetedStocks"]+=1
            try:
                candidates=set()
                for current in ("Y","N"):
                    data=query(token,"index_member_all",ts_code=c,is_new=current)
                    for row in data.to_dict("records"):
                        start=date8(row.get("in_date"))
                        raw_end=row.get("out_date")
                        end="99999999" if current=="Y" and (pd.isna(raw_end) or not raw_end) else date8(raw_end)
                        name=row.get("l1_name")
                        if row.get("ts_code")==c and start and end and start<end and name in taxonomy:
                            candidates.add((start,end,name))
                targeted[c]=candidates
            except Exception:
                industry_lookup["targetedFailures"]+=1
        found={n for a,b,n in targeted[c] if a<=day<b}
        if len(found)==1:
            industry_lookup["targetedFilledObservations"]+=1
            return next(iter(found))
        if len(found)>1:
            industry_lookup["targetedConflicts"]+=1
        return None

    industry_sessions=collections.defaultdict(list)
    raw=collections.defaultdict(list);prices=collections.defaultdict(list);ref=collections.defaultdict(lambda:1000.)
    wins={};counts=collections.Counter();prev={};previous_members={};units={};broken={};coverage=[]
    resolver=VerifiedBasketPrices(os.environ.get("TUSHARE_TOKEN",""))
    marks={};prev_day=None
    industry_gaps=collections.Counter();industry_ambiguous=collections.Counter()
    for day,cur in rows(db):
        # Membership rebalance uses previous actual market-session close and cap.
        for k,ev in events.items():
            if day not in ev:continue
            codes=ev[day];previous_members[k]=set(codes)
            if k in broken:continue
            opening={}
            for c in codes:
                r=prev.get(c)
                if not r or not valid(r.get("mcap")) or not valid(r.get("adj_close")):
                    r=resolver.get(c,prev_day,marks.get(c)) if prev_day else None
                if r and valid(r.get("mcap")) and valid(r.get("adj_close")):opening[c]=r
            if len(opening)!=len(codes):
                broken[k]={"date":datefmt(day),"reason":"missing prior close or cap at rebalance","codes":sorted(set(codes)-set(opening))};continue
            total=sum(r["mcap"] for r in opening.values())
            units[k]={c:ref[k]*r["mcap"]/total/r["adj_close"] for c,r in opening.items()}
        # Fixed units between rebalance nodes. No reweighting for missing quotes.
        for k,u in units.items():
            if k in broken:continue
            held={}
            for c in u:
                r=cur.get(c)
                if not r or not valid(r.get("adj_close")):
                    r=resolver.get(c,day,marks.get(c))
                if r and valid(r.get("adj_close")):held[c]=r
            missing=sorted(set(u)-set(held))
            if missing:
                broken[k]={"date":datefmt(day),"reason":"unresolved held constituent price after direct daily/suspension lookup","count":len(missing),"codes":missing};continue
            ref[k]=sum(q*held[c]["adj_close"] for c,q in u.items())
            marks.update(held)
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
                    else:
                        industry_gaps[c]+=1
                        if sum(1 for a,b,n in intervals[c] if a<=day<b)>1:industry_ambiguous[c]+=1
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
        if eligible:
            coverage.append((day,known,eligible))
            for label in taxonomy:
                key="industry:"+label
                if key in weighted:
                    industry_sessions[label].append((day,weighted[key][2]))
        marks.update({c:r for c,r in cur.items() if valid(r.get("adj_close"))})
        prev=cur;prev_day=day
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
    audit["basketPriceRepair"]=dict(resolver.counts)
    audit["industrySupplementLookup"]=dict(industry_lookup)
    audit["industryMissingObservations"]=sum(industry_gaps.values())
    audit["industryMissingStockCount"]=len(industry_gaps)
    audit["industryAmbiguousObservations"]=sum(industry_ambiguous.values())
    audit["industryGapLargestCounts"]=[n for c,n in industry_gaps.most_common(10)]
    # The missing codes are kept in runner memory, not published as vendor data.
    print("INDUSTRY_GAP_COUNTS",len(industry_gaps),sum(industry_gaps.values()),flush=True)
    daily=sorted(coverage,key=lambda x:(x[1]/x[2],x[0]))
    audit["industryDateCoverage"]={
        "daysBelow995":sum(n*1000<995*d for _,n,d in daily),
        "worstDates":[{"date":datefmt(day),"known":n,"eligible":d} for day,n,d in daily[:10]],
    }
    audit["industryLocalSeries"]={
        label:{"sessionsWithMembers":len(samples),
               "sessionsWithoutMembers":len(coverage)-len(samples),
               "firstDate":datefmt(samples[0][0]) if samples else None,
               "minimumKnownMembers":min((n for _,n in samples),default=0)}
        for label in sorted(taxonomy) for samples in [industry_sessions[label]]
    }
    # Missing labels cannot be used to construct actual per-industry denominators.
    audit["industryLocalCoverageIdentifiable"]=not industry_gaps
    audit["industryOverallThresholdMet"]=audit["industryCoverage"]>=0.995
    audit["fullPDFVerified"]=False
    return S,B,audit
def self_check():
    self_test()
    assert percentile([10,20,20,40])==[25.,62.5,62.5,100.]
    assert abs(bias_series([(str(20180101+i),100.,1) for i in range(20)],"20180101")[0]["bias"])<1e-12
    print("PDF display-rank and EMA20 checks passed")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--self-test",action="store_true");a=p.parse_args()
    if a.self_test:self_check()
