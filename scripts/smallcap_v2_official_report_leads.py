"""Public CNINFO announcement search pilot on exact unresolved issuer-period leads.
Never infer values or treat a found report as a verified financial repair.
"""
import json,re,time,datetime,sys
from pathlib import Path
from collections import Counter,defaultdict
from urllib.parse import urljoin,urlparse
import requests
from smallcap_v2_full_history_research import unseal,seal
from smallcap_v2_2024_minimal_research import ALIASES
from zoneinfo import ZoneInfo

BASE="https://www.cninfo.com.cn"
def day(s):return f"{s[:4]}-{s[4:6]}-{s[6:]}"
def requests_list(root):
    groups=defaultdict(set)
    for year in (2018,2023):
        for e in unseal(root/f"finance-queue-{year}.enc")["entries"]:
            for g in e["source_requests"]:
                groups[(e["code"],e["signal"],g["period"])].add((g["table"],g["field"]))
    return groups
def main(root):
    groups=requests_list(root); counts=Counter(); output=[]
    session=requests.Session()
    reverse=defaultdict(list)
    for k,v in ALIASES.items():reverse[v].append(k)
    identities={}
    def post(path,data):
        time.sleep(.75)
        resp=session.post(BASE+path,data=data,timeout=15)
        resp.raise_for_status()
        return resp.json()
    def org(code):
        if code in identities:return identities[code]
        result=post("/new/information/topSearch/query",{"keyWord":code,"maxNum":10})
        rows=result if isinstance(result,list) else result.get("data",[])
        matches={str(r.get("orgId")) for r in rows if str(r.get("code",r.get("secCode","")))==code and r.get("orgId")}
        identities[code]=next(iter(matches)) if len(matches)==1 else None
        return identities[code]
    def search(raw,period,signal):
        numeric=raw.split(".")[0]; oid=org(numeric)
        if not oid:return []
        year=period[:4]
        marker={"0331":"第一季度报告","0630":"半年度报告","0930":"第三季度报告","1231":"年度报告"}[period[4:]]
        col={"SZ":"szse","SH":"sse","BJ":"bse"}.get(raw.split(".")[-1],"szse")
        payload={"pageNum":1,"pageSize":30,"column":col,"tabName":"fulltext","plate":"",
                 "stock":numeric+","+oid,"searchkey":year+"年"+marker,"secid":"","category":"",
                 "trade":"","seDate":day(period)+"~"+day(signal),"sortName":"time","sortType":"asc","isHLtitle":"false"}
        data=post("/new/hisAnnouncement/query",payload)
        out=[]
        for r in data.get("announcements") or []:
            title=re.sub("<[^>]*>","",str(r.get("announcementTitle","")))
            if str(r.get("secCode"))!=numeric or year not in title or marker not in title or any(x in title for x in ("摘要","取消","更正公告","补充公告")):continue
            stamp=r.get("announcementTime")
            if not isinstance(stamp,(float,int)):continue
            d=datetime.datetime.fromtimestamp(stamp/1000,ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
            if not period<=d<signal:continue
            path=str(r.get("adjunctUrl",""))
            url=urljoin("https://static.cninfo.com.cn/",path)
            if urlparse(url).hostname!="static.cninfo.com.cn" or not url.lower().endswith(".pdf"):continue
            out.append({"title":title,"date":d,"url":url,"source_code":numeric})
        return out
    for (code,signal,period),fields in sorted(groups.items()):
        found=[]
        for raw in [code,*reverse[code]]:
            try:found.extend(search(raw,period,signal));counts["source_queries_completed"]+=1
            except (requests.RequestException,ValueError,KeyError,TypeError,AttributeError):counts["source_query_failed"]+=1
            if found:break
        counts["issuer_periods_checked"]+=1
        counts["issuer_periods_with_dated_pdf_lead"]+=bool(found)
        counts["fields_with_dated_pdf_lead"]+=len(fields) if found else 0
        output.append({"code":code,"signal":signal,"period":period,"fields":sorted(fields),"pdf_leads":found})
        if counts["issuer_periods_checked"]%20==0:print(json.dumps({"progress":dict(counts)}),flush=True)
    seal(Path("official-report-leads.enc"),{"rows":output,"scope":"date and code screened PDF leads only; numerical fields not extracted or accepted"})
    status={"counts":dict(counts),"scope":"CNINFO public search; no confirmed numerical repair; BSE/NEEQ fallback still needed if source returns no lead"}
    Path("official-report-leads.json").write_text(json.dumps(status))
    print(json.dumps(status),flush=True)
if __name__=="__main__":main(Path(sys.argv[1]))
