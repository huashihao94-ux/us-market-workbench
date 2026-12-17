"""Collect official SEC evidence for only the 41 unresolved execution cases.
Do not infer a return from an action tag, delisting or filing metadata.
Pre-2004 8-K Item 2 and amendments are retained, as are termination filings.
"""
import collections,datetime as dt,json,os,pathlib,re,sys,time,hashlib,html
from urllib.request import Request,urlopen
from urllib.error import HTTPError
import duckdb
from sharadar_private_read import restore,attach,encrypt_output
from sharadar_factor_sec_leads import cik_from_sec_url

FORMS={"8-K","8-K/A","6-K","6-K/A","25","25-NSE","25/A","15-12B","15-12G","15-15D","SC 13E3","SC 13E3/A"}
EVENT={"acquisitioncash","acquisitionstock","acquisitionelectcash","acquisitionelectstock","acquisitionby","mergerto","delisted","spinoff"}
def links(cik,days,records):
    out={}
    for form,items,stamp,acc,doc in zip(*(records.get(k,[]) for k in
                ("form","items","filingDate","accessionNumber","primaryDocument"))):
        if form not in FORMS or not re.fullmatch(r"\d{10}-\d{2}-\d{6}",acc or "") or not re.fullmatch(r"[\w.-]+\.(?:htm|html|txt)",doc or "",re.ASCII):continue
        try:d=dt.date.fromisoformat(stamp)
        except (TypeError,ValueError):continue
        distance=min(abs((d-day).days) for day in days)
        if distance>8:continue
        tags=set(re.split(r"[;,\s]+",items or ""))
        # 2004 modernization changed item numbering; older submissions may
        # omit item metadata entirely. Keep both instead of dropping them.
        priority=0 if form in {"8-K","8-K/A"} and (tags&{"2.01","2","02","3.01"}) else 1 if form.startswith(("8-K","6-K","25")) else 2
        url=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-','')}/{doc}"
        out[url]={"url":url,"form":form,"items":items,"date":stamp,"distance":distance,"priority":priority}
    return out
def selftest():
    stamp=dt.date(2001,1,3)
    z={"form":["8-K","8-K/A","25-NSE"],"items":["2","2.01",""],"filingDate":["2001-01-03","2001-01-04","2001-01-05"],"accessionNumber":["0000000001-01-000001","0000000001-01-000002","0000000001-01-000003"],"primaryDocument":["a.txt","b.htm","c.htm"]}
    assert len(links("0000000001",{stamp},z))==3
def main(root):
    selftest()
    restore(root/"replay.enc",root/"replay.json")
    a=json.loads((root/"replay.json").read_text())
    rows=a["anomalyRecords"]
    if a["expectedMonths"]!=312 or a["validMonths"]!=272 or len(rows)!=41 or len({x["month"] for x in rows})!=40:raise ValueError("wrong active execution baseline")
    conn=duckdb.connect();attach(conn,root,"tickers");cs=collections.Counter();cases=[]
    ua=os.environ.get("SEC_USER_AGENT") or "StockPoolResearch huashihao94-ux@users.noreply.github.com"
    cache={}
    def request(url,limit=4_000_000):
        if url not in cache:
            time.sleep(.28)
            with urlopen(Request(url,headers={"User-Agent":ua,"Accept":"*/*"}),timeout=12) as r:
                data=r.read(limit+1)
                if len(data)>limit:raise ValueError("response exceeds limit")
                cache[url]=data
        return cache[url]
    def directory(name):
        if not re.fullmatch(r"CIK\d{10}(?:-submissions-\d+)?\.json",name):raise ValueError("bad SEC path")
        return json.loads(request("https://data.sec.gov/submissions/"+name))
    blocked=False
    for row in rows:
        rec={"case":row,"status":"unresolved","filings":[]}
        cases.append(rec)
        ids={str(v.get("permaticker") or "").strip() for v in row["identities"]}-{""}
        if len(ids)!=1:cs["nonunique_archive_identity"]+=1;continue
        meta=conn.execute("""SELECT DISTINCT secfilings,CAST(lastpricedate AS VARCHAR) FROM tickers
          WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)=? AND trim(permaticker)=?""",
          [row["ticker"],next(iter(ids))]).fetchall()
        ciks={cik_from_sec_url(x[0]) for x in meta}
        if len(ciks)!=1 or None in ciks:cs["missing_unique_cik"]+=1;continue
        cik=next(iter(ciks));rec["cik"]=cik;cs["unique_cik"]+=1
        event_dates={dt.date.fromisoformat(e["date"]) for e in row.get("actionLeads",[]) if e["action"] in EVENT}
        dates=event_dates|{dt.date.fromisoformat(row["entry_date"]),dt.date.fromisoformat(row["exit_date"])}
        dates.update(dt.date.fromisoformat(x[1]) for x in meta if x[1] and abs((dt.date.fromisoformat(x[1])-dt.date.fromisoformat(row["exit_date"])).days)<45)
        if blocked:cs["sec_access_blocked_skipped"]+=1;continue
        try:
            f=directory("CIK"+cik+".json")["filings"]
            candidates=links(cik,dates,f["recent"])
            for p in f.get("files",[]):
                lo,hi=map(dt.date.fromisoformat,(p["filingFrom"],p["filingTo"]))
                if any(lo<=d+dt.timedelta(days=8) and hi>=d-dt.timedelta(days=8) for d in dates):
                    candidates.update(links(cik,dates,directory(p["name"])))
            rec["filings"]=sorted(candidates.values(),key=lambda x:(x["priority"],x["distance"],x["date"],x["url"]))
            if not candidates:cs["no_candidate_filing"]+=1;continue
            cs["cases_with_filing_metadata"]+=1
            # Fetch a few high-priority original documents per case, retain
            # hashes and context, not settlement assertions. No raw rows in logs.
            for f in rec["filings"][:5]:
                try:
                    data=request(f["url"])
                    t=html.unescape(re.sub(r"<[^>]+>"," ",data.decode("utf-8","replace")))
                    t=re.sub(r"\s+"," ",t)
                    snippets=[]
                    for m in re.finditer(r"(?i)effective time|cash consideration|per share in cash|converted into|cease[d]? trading|fractional shares|merger consideration|completed the acquisition|consummated the merger",t):
                        snippets.append(t[max(0,m.start()-250):m.end()+350])
                        if len(snippets)>=35:break
                    f.update(sha256=hashlib.sha256(data).hexdigest(),term_excerpts=snippets)
                    cs["documents_received"]+=1
                except Exception as exc:
                    cs["document_error_"+str(getattr(exc,"code",type(exc).__name__))]+=1
                    if getattr(exc,"code",None) in (403,429):break
            if any(f.get("term_excerpts") for f in rec["filings"]):
                rec["status"]="public_terms_candidates";cs["cases_with_term_text"]+=1
        except Exception as exc:
            cs["directory_error_"+str(getattr(exc,"code",type(exc).__name__))]+=1
            if getattr(exc,"code",None) in (403,429):blocked=True
    conn.close()
    p=root/"case-evidence.json";p.write_text(json.dumps(cases,ensure_ascii=False))
    encrypt_output(p,pathlib.Path(sys.argv[2]));p.unlink()
    print(json.dumps({"activeExecutionDataOnly":{"records":len(rows),"months":40,"counts":dict(cs),"formalRepairs":0,"noReplay":True}}),flush=True)
if __name__=="__main__":main(pathlib.Path(sys.argv[1]))
