"""Prioritize the latest 34 missing research months; no inferred returns."""
import collections,datetime as dt,json,os,pathlib,re,sys,time
from urllib.request import Request,urlopen
import duckdb
from sharadar_private_read import restore,attach
from sharadar_factor_sec_leads import cik_from_sec_url,closing_filings

def main(root):
    restore(root/"replay.enc",root/"replay.json")
    a=json.loads((root/"replay.json").read_text())
    assert a["expectedMonths"]==312 and a["validMonths"]==278
    rows=a["anomalyRecords"]
    freq=collections.Counter(x["month"] for x in rows)
    assert len(rows)==35 and len(freq)==34
    db=duckdb.connect()
    attach(db,root,"tickers")
    groups=collections.Counter()
    candidates=[]
    for row in rows:
        events=row.get("actionLeads",[])
        codes={v["action"] for v in events}
        kind=("stock_or_election" if codes & {"acquisitionstock","acquisitionelectcash","acquisitionelectstock"}
              else "cash" if "acquisitioncash" in codes else "other")
        groups[kind]+=1
        ids={str(v["permaticker"]).strip() for v in row["identities"]}
        if len(ids)!=1:continue
        meta=db.execute("""SELECT DISTINCT secfilings FROM tickers
          WHERE lower("table") IN ('stocks','sep','sharadar/sep')
          AND trim(ticker)=? AND trim(permaticker)=?""",
          [row["ticker"],next(iter(ids))]).fetchall()
        ciks={cik_from_sec_url(v[0]) for v in meta}
        if len(ciks)!=1 or None in ciks:continue
        dates={v["date"] for v in events if v["action"] in
               ("acquisitioncash","acquisitionstock","acquisitionelectcash","acquisitionelectstock","acquisitionby","mergerto")}
        for day in dates:
            candidates.append((freq[row["month"]]==1,kind,next(iter(ciks)),day))
    db.close()
    candidates=sorted(set(candidates),key=lambda x:(not x[0],x[1]!="cash",x[2],x[3]))
    # Public issuer directories only, not the licensed ticker names or trade prices.
    report={"baselineMonths":278,"missingMonths":34,"missingCases":35,
            "monthsByCaseCount":dict(collections.Counter(freq.values())),
            "caseTypes":dict(groups),"targets":{"97pct":303,"98pct":306,"100pct":312},
            "publicIssuerDirectories":list(dict.fromkeys("https://data.sec.gov/submissions/CIK"+x[2]+".json" for x in candidates)),
            "publicClosingFilings":[],"lookupErrors":{},"verifiedRepairs":0}
    print(json.dumps({"triage":report}),flush=True)
    cache={}
    ua=os.environ.get("SEC_USER_AGENT") or "StockPoolResearch huashihao94-ux@users.noreply.github.com"
    def load(name):
        if not re.fullmatch(r"CIK\d{10}(?:-submissions-\d+)?\.json",name):raise ValueError("unexpected SEC path")
        if name not in cache:
            time.sleep(.35)
            with urlopen(Request("https://data.sec.gov/submissions/"+name,headers={"User-Agent":ua}),timeout=8) as res:
                cache[name]=json.load(res)
        return cache[name]
    for single,kind,cik,day in candidates:
        try:
            event=dt.date.fromisoformat(day)
            filings=load("CIK"+cik+".json")["filings"]
            links=closing_filings(cik,event,filings["recent"])
            for prior in filings.get("files",[]):
                if dt.date.fromisoformat(prior["filingFrom"])<=event+dt.timedelta(days=8) and dt.date.fromisoformat(prior["filingTo"])>=event:
                    links.extend(closing_filings(cik,event,load(prior["name"])))
            report["publicClosingFilings"].extend(x[1] for x in links)
        except Exception as e:
            k=type(e).__name__+str(getattr(e,"code",""))
            report["lookupErrors"][k]=report["lookupErrors"].get(k,0)+1
            if getattr(e,"code",None) in (403,429):break
    report["publicClosingFilings"]=list(dict.fromkeys(report["publicClosingFilings"]))
    print(json.dumps({"latestGapEvidence":report}),flush=True)

if __name__=="__main__":main(pathlib.Path(sys.argv[1]))
