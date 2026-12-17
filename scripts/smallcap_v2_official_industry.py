"""Verify official dated industry histories against existing gap ledger, without treating retrospective records as certified point-in-time facts."""
import bisect, hashlib, io, json, sqlite3, sys
from pathlib import Path
from collections import Counter, defaultdict
import pandas as pd
import requests
from smallcap_v2_parallel_evidence import issues, finish

BASE="https://www.swsresearch.com/swindex/pdf/SwClass2021/"
root=Path(sys.argv[1]);out=Path(sys.argv[2])
def download(name):
    r=requests.get(BASE+name,headers={"User-Agent":"Mozilla/5.0"},timeout=(15,60))
    r.raise_for_status()
    b=r.content
    if not (b.startswith(bytes.fromhex("d0cf11e0a1b11ae1")) or b.startswith(b"PK")):
        raise ValueError("official download was not an Excel file")
    print(json.dumps({"officialSource":name,"bytes":len(b),"sha256":hashlib.sha256(b).hexdigest()}),flush=True)
    return pd.read_excel(io.BytesIO(b),dtype=str)
local=root/"source.xls"
if local.is_file():
    if hashlib.sha256(local.read_bytes()).hexdigest()!="15979d9cf8a3b83ccc8dadc967de52f35e667b4f4da5e4e4e3dd5a8bb1f17402": raise ValueError("user-provided source hash mismatch")
    df=pd.read_excel(local,dtype=str)
else: df=download("StockClassifyUse_stock.xls")
cols=["股票代码","计入日期","行业代码","更新日期"]
if not all(c in df for c in cols): raise ValueError("unexpected official source columns")
hist=defaultdict(lambda:defaultdict(set)); counts=Counter()
for code,start,industry,update in df[cols].itertuples(index=False,name=None):
    code=str(code).strip().zfill(6);industry=str(industry).strip()
    a=pd.to_datetime(start,errors="coerce");u=pd.to_datetime(update,errors="coerce")
    if len(code)!=6 or not code.isdigit() or not industry.isdigit() or len(industry)!=6 or pd.isna(a):
        counts["invalidOfficialRows"]+=1;continue
    hist[code][a.strftime("%Y%m%d")].add((industry,None if pd.isna(u) else u.strftime("%Y%m%d")))
    counts["usableOfficialHistoryRows"]+=1
counts["officialNumericIssuerCodes"]=len(hist)
days={c:sorted(v) for c,v in hist.items()}
dbpath=root/"official-industry.sqlite"
with sqlite3.connect(dbpath) as db:
    db.execute("CREATE TABLE evidence(code TEXT,signal TEXT,industry TEXT,status TEXT,payload TEXT,PRIMARY KEY(code,signal))")
    targets={(c,d) for _,d,c,_ in issues(root,"market",["missingOrAmbiguousRetrospectiveIndustryAtSignal"])}
    counts["targetSignalRecords"]=len(targets)
    for code,day in sorted(targets):
        raw=code.split(".")[0]
        stamp=days.get(raw,[])
        idx=bisect.bisect_right(stamp,day)-1
        value=None; data={}
        if local.is_file() and day>"20220929": status="beyondLocalSourceSnapshot"
        elif idx<0: status="noExactNumericCodeEffectiveDate"
        else:
            a=stamp[idx]; versions=hist[raw][a]
            choices={v[0] for v in versions}
            data={"sourceEffective":a,"sourceUpdates":sorted(v[1] or "" for v in versions),"rawCode":raw}
            if len(choices)!=1:status="conflictingOfficialEffectiveInterval"
            else:
                v=next(iter(choices));value=v
                if any(u and u<=day for _,u in versions):status="uniqueDatedSourceUpdatedBySignalCandidate"
                else:status="uniqueRetrospectiveSourceCandidate"
                # A raw numeric code, dated version taxonomy, and its first-level
                # classification still require identity and author-rule checks.
        counts[status]+=1
        db.execute("INSERT INTO evidence VALUES(?,?,?,?,?)",(code,day,value,status,json.dumps(data)))
finish(dbpath,out,counts,"official_industry_history_gap")
