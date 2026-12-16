"""Look up official date-scoped announcement indexes; match target symbols locally."""
from collections import defaultdict, Counter
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_warmup import listing_payload

ENDPOINT="https://www.cninfo.com.cn/new/hisAnnouncement/query"
def pull(lo,hi,query,column,page):
    args={"pageNum":page,"pageSize":50,"column":column,"tabName":"fulltext","plate":"","stock":"",
            "searchkey":query,"secid":"","category":"","trade":"",
            "seDate":str(lo)+"~"+str(hi),"sortName":"time","sortType":"asc","isHLtitle":"false"}
    req=Request(ENDPOINT,data=urlencode(args).encode(),headers={"User-Agent":"Workbench historical public-filings audit",
            "Content-Type":"application/x-www-form-urlencoded; charset=UTF-8","Referer":"https://www.cninfo.com.cn/"})
    with urlopen(req,timeout=7) as resp:
        return json.loads(resp.read(2000000))

def main(root,dest):
    raw=(root/"m1-gap.enc").read_bytes()
    key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    pack=json.loads(AESGCM(key).decrypt(raw[:12],raw[12:],b"m1-2013-asof-gap-v1"))
    target={x["code"]:x["fields"][0][1] for x in pack["records"]}
    if len(target)!=38:
        raise ValueError("unexpected evidence scope")
    listings=defaultdict(set)
    for x in listing_payload(root/"metadata.enc.json"):
        if x.get("ts_code") in target and x.get("list_date"):
            listings[x["ts_code"]].add(datetime.strptime(x["list_date"],"%Y%m%d").date())
    work=defaultdict(set)
    cutoff=date(2013,12,30)
    for code in target:
        if len(listings[code])!=1: continue
        d=next(iter(listings[code]))
        column="szse" if code.endswith(".SZ") else "sse"
        if d<=date(2013,4,30):
            for lo,hi in [(date(2013,4,1),date(2013,4,15)),(date(2013,4,16),date(2013,4,24)),(date(2013,4,25),date(2013,4,30))]:
                work[lo,hi,"第一季度报告",column].add(code.split(".")[0])
        if d<=date(2012,4,30):
            for lo,hi in [(date(2012,4,1),date(2012,4,15)),(date(2012,4,16),date(2012,4,24)),(date(2012,4,25),date(2012,4,30))]:
                work[lo,hi,"第一季度报告",column].add(code.split(".")[0])
        lo=max(date(2012,1,1),d-timedelta(days=21))
        hi=min(cutoff,d+timedelta(days=2))
        if lo<=hi: work[lo,hi,"上市公告书",column].add(code.split(".")[0])
        if d>date(2012,4,30):
            # An issuer not listed at quarter-end may have no standalone
            # periodic report. The original full IPO filing is a distinct
            # lawful source, but it may omit the requested quarter.
            prospectus_lo=max(date(2012,4,1),d-timedelta(days=35))
            if prospectus_lo<=hi:
                work[prospectus_lo,hi,"招股说明书",column].add(code.split(".")[0])
    # Distinct route: look for 2012 Q1 in 2013 Q1 prior-year comparison columns.
    # A later filing is evidence only, never assume it is unrestated.
    work={k:v for k,v in work.items() if k[0].year==2013 and k[2]=="第一季度报告"}
    found={}
    counts=Counter()
    attempted=0
    for (lo,hi,query,column),codes in sorted(work.items()):
        try:
            for page in range(1,5):
                attempted+=1
                res=pull(lo,hi,query,column,page)
                time.sleep(.22)
                if "announcements" not in res:
                    raise ValueError("unrecognized public catalog response")
                counts["successfulPages"]+=1
                for row in res.get("announcements") or []:
                    code=str(row.get("secCode") or "").zfill(6)
                    title=re.sub("<[^>]*>","",str(row.get("announcementTitle") or ""))
                    p=str(row.get("adjunctUrl") or "")
                    if code not in codes or not re.fullmatch(r"finalpage/\d{4}-\d{2}-\d{2}/[0-9]+\.pdf",p,re.I): continue
                    stamp=date.fromisoformat(p.split("/")[1])
                    if not lo<=stamp<=hi or stamp>cutoff: continue
                    if query=="第一季度报告" and not all(x in title for x in ("2013","第一季度","报告")): continue
                    if query=="上市公告书" and not all(x in title for x in ("上市","公告书")): continue
                    if query=="招股说明书" and ("招股说明书" not in title or any(
                        x in title for x in ("摘要","提示性公告","申报稿","更正","英文"))): continue
                    if any(x in title for x in ("摘要","更正","英文")): continue
                    found[(code,p)]={"code":code,"kind":"2013Q1_comparative_candidate","disclosed":str(stamp),"officialDocument":"https://static.cninfo.com.cn/"+p}
                if not res.get("hasMore"): break
            else:
                counts["paginationCappedWindows"]+=1
        except Exception as e:
            counts["queryError_"+type(e).__name__]+=1
            if sum(n for k,n in counts.items() if k.startswith("queryError_"))>=5 and counts["successfulPages"]==0: break
    result={"auditedIssuers":len(target),"windows":len(work),"attemptedPages":attempted,"digitalCatalogMatchedIssuers":len({k for k,_ in found}),
            "matchedDocuments":len(found),"fullProspectusIssuers":len({v["code"] for v in found.values() if v["kind"]=="招股说明书"}),"counts":dict(counts),"recognizedFinancialValues":0}
    packet=json.dumps({"summary":result,"documents":list(found.values())},ensure_ascii=False).encode()
    nonce=os.urandom(12)
    dest.write_bytes(nonce+AESGCM(key).encrypt(nonce,packet,b"q1-2012-primary-filings-catalog-v1"))
    print(json.dumps({"q1_2012_primary_filings_catalog":result}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
