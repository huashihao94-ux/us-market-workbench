"""Targeted second-source acquisition: no invented values or production publication."""
import datetime as dt, hashlib, html, json, math, re, sqlite3, subprocess, sys, tempfile, time, unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urljoin,urlparse
import pandas as pd
import smallcap_v2_final_source_audit as audit
from smallcap_v2_bulk_collect import restore,encrypt
from smallcap_v2_parallel_evidence import issues
from smallcap_v2_2024_minimal_research import lift,ALIASES,present
from smallcap_v2_dividend_notice import API,STATIC,TITLE,build_session,matches_label_date,certifies
from smallcap_v2_dividend_repair import identity,certified_kind
from smallcap_v2_dividend_audit import term_failures
from smallcap_v2_offline_audit import METRICS
last=0.
original=audit.bulk_query
def pace(*args,**kw):
    global last
    time.sleep(max(0,last-time.monotonic()))
    last=time.monotonic()+1.2
    return original(*args,**kw)
audit.bulk_query=pace
def persist(root,db,counts,mode):
    encrypt(db,root/"evidence.enc")
    summary={"mode":mode,"counts":dict(counts),"formal":False,"productionChanged":False}
    (root/"summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary),flush=True)
def industry(root):
    targets=defaultdict(set); counts=Counter()
    restore(root/"prior-industry.enc",root/"prior.sqlite")
    restore(root/"accepted-industry.enc",root/"accepted.sqlite")
    with sqlite3.connect(root/"accepted.sqlite") as db:
        accepted=set(db.execute("SELECT code,signal FROM verified"))
    with sqlite3.connect(root/"prior.sqlite") as db:
        for c,d in db.execute("SELECT code,signal FROM evidence WHERE status='direct_query_incomplete'"):
            if (c,d) not in accepted:targets[c].add(d)
    aliases=defaultdict(set)
    for a,b in ALIASES.items():aliases[b].update((a,b))
    p=root/"result.sqlite"
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE evidence(code TEXT,signal TEXT,industry TEXT,status TEXT,payload TEXT,PRIMARY KEY(code,signal))")
        for c,days in sorted(targets.items()):
            source=[];failed=False; counts["issuers_retried"]+=1
            for raw in sorted(aliases.get(c,{c})):
                for flag in ("Y","N"):
                    try:
                        rows=audit.provider_pages("index_member_all",{"ts_code":raw,"is_new":flag},"l1_code,l1_name,ts_code,in_date,out_date,is_new")
                        if any(lift(r.get("ts_code"))!=c for r in rows):raise ValueError("issuer mismatch")
                        source.extend(rows)
                    except Exception:failed=True;counts["query_failed"]+=1
            for d in sorted(days):
                keys={r["l1_code"] for r in source if r.get("l1_code") and present(r.get("in_date")) and r["in_date"]<=d and (not r.get("out_date") or (present(r["out_date"]) and d<r["out_date"]))}
                state="incomplete" if failed else "unique_dated_candidate" if len(keys)==1 else "conflict" if len(keys)>1 else "no_dated_membership"
                db.execute("INSERT INTO evidence VALUES(?,?,?,?,?)",(c,d,next(iter(keys)) if state=="unique_dated_candidate" else None,state,json.dumps(source,ensure_ascii=False)))
                counts[state]+=1
            db.commit()
    persist(root,p,counts,"industry")
def finance(root):
    targets=defaultdict(set);counts=Counter()
    for kind,d,c,detail in issues(root,"finance",["activeIssuerNoUsableReportAtPeriod","noOriginalConsolidatedVersion","financialVersionFieldMissingOrConflict","invalidFinancialDisclosureOrKey"]):
        if detail.split(":")[0] in METRICS and c:targets[d].add((c,detail.split(":")[0]))
    p=root/"result.sqlite"; consecutive=0
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE evidence(code TEXT,period TEXT,endpoint TEXT,status TEXT,payload TEXT,PRIMARY KEY(code,period,endpoint))")
        for i,(period,keys) in enumerate(sorted(targets.items(),reverse=True),1):
            by=defaultdict(list);failed=False
            try:
                rows=audit.provider_pages("disclosure_date",{"end_date":period},"ts_code,end_date,ann_date,pre_date,actual_date,modify_date")
                if any(r.get("end_date")!=period for r in rows):raise ValueError("period mismatch")
                for r in rows:by[r.get("ts_code")].append(r)
                consecutive=0
            except Exception:failed=True;consecutive+=1;counts["quarter_query_failed"]+=1
            for c,ep in sorted(keys):
                rr=by[c]; actual={r["actual_date"] for r in rr if present(r.get("actual_date")) and r["actual_date"]>period}
                state="query_failed" if failed else "unique_actual_disclosure_evidence" if len(actual)==1 else "conflicting_actual_dates" if len(actual)>1 else "no_actual_disclosure"
                counts[state]+=1
                db.execute("INSERT INTO evidence VALUES(?,?,?,?,?)",(c,period,ep,state,json.dumps(rr,ensure_ascii=False)))
            db.commit()
            counts["quarters_checked"]+=1
            if i%5==0:print(json.dumps({"financial_disclosure_progress":dict(counts)}),flush=True)
            if consecutive>=6:break
    counts["target_keys"]=sum(map(len,targets.values()))
    persist(root,p,counts,"finance")
def normalized(text):return re.sub(r"\s+","",unicodedata.normalize("NFKC",text))
def money_and_base(t,old):
    # Strictly match labelled dates, original issuer event and explicit pre-tax terms.
    if not re.fullmatch(r"[0-9]{6}\.(?:SH|SZ|BJ)",str(old.get("ts_code",""))):return None
    if not all(present(old.get(k)) for k in ("end_date","record_date","ex_date","imp_ann_date")):return None
    if not (matches_label_date(t,"股权登记日",old["record_date"]) and matches_label_date(t,"除权(?:除息)?日",old["ex_date"])):return None
    year=str(old["end_date"])[:4]
    if not re.search(year+r"(?:年|年度)",t):return None
    # Only explicit gross cash per ten shares; reject conflicting matches.
    cash={float(x)/10 for x in re.findall(r"每10股(?:派发|派送|派)现金(?:红利|股利)?(?:人民币)?([0-9]+(?:\.[0-9]+)?)元(?:人民币)?[（(]含税[）)]",t)}
    cash|={float(x)/10 for x in re.findall(r"每10股(?:派发|派送|派)现金(?:红利|股利)?(?:人民币)?[（(]含税[）)]([0-9]+(?:\.[0-9]+)?)元",t)}
    bases={float(x.replace(",",""))/10000 for x in re.findall(r"(?:以|基数为|基数为人民币)([0-9][0-9,]*(?:\.[0-9]+)?)股(?:为基数|为分配基数|为权益分派基数)",t)}
    if len(cash)>1 or len(bases)>1:return None
    # Do not overwrite a populated field, or infer an unlabelled payment date.
    result=dict(old)
    def put(k,v):
        current=old.get(k)
        if current not in (None,""):
            try:return math.isclose(float(current),v,rel_tol=1e-7,abs_tol=1e-10)
            except (TypeError,ValueError):return False
        result[k]=v;return True
    if len(bases)==1 and not put("base_share",next(iter(bases))):return None
    if len(cash)==1 and next(iter(cash))>0:
        if not put("cash_div_tax",next(iter(cash))):return None
        dates=set()
        for y,m,d in re.findall(r"(?:现金红利发放日|现金红利派发日|现金红利发放日期|现金红利派发日期)[：:]?([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日",t):
            try:dates.add(dt.date(int(y),int(m),int(d)).strftime("%Y%m%d"))
            except ValueError:pass
        if len(dates)>1:return None
        if len(dates)==1:
            v=next(iter(dates))
            if present(old.get("pay_date")) and old["pay_date"]!=v:return None
            result["pay_date"]=v
    elif not cash and certifies(t,old):
        if not put("cash_div_tax",0):return None
        # Preserve positive stock distribution only if actually provided, or
        # explicitly transcribed single stock-only distribution.
        rates={float(x)/10 for x in re.findall(r"每10股(?:转增|送)(?:红股)?([0-9]+(?:\.[0-9]+)?)股",t)}
        if len(rates)==1 and not any(old.get(k) for k in ("stk_div","stk_bo_rate","stk_co_rate")):
            result["stk_div"]=next(iter(rates))
    day=pd.Timestamp(old["ex_date"]).date()
    kind=certified_kind(result,day)
    return (kind,result) if kind and result!=old else None
def index_pages(session,day,column):
    date=dt.datetime.strptime(day,"%Y%m%d").date().isoformat()
    result=[];seen=set()
    for page in range(1,101):
        time.sleep(.4)
        resp=session.post(API,data={"pageNum":str(page),"pageSize":"30","column":column,"tabName":"fulltext","plate":"","stock":"","searchkey":"实施公告","secid":"","category":"","trade":"","seDate":date+"~"+date,"sortName":"","sortType":"","isHLtitle":"false"},timeout=(8,20))
        resp.raise_for_status();body=resp.json()
        if "announcements" not in body:raise ValueError("missing disclosure list")
        rows=body.get("announcements") or []
        if not rows:break
        f=hashlib.sha256(json.dumps(rows,sort_keys=True,ensure_ascii=False).encode()).digest()
        if f in seen:raise ValueError("repeated announcement page")
        seen.add(f);result.extend(rows)
        if body.get("hasMore") is False or (len(rows)<30 and not body.get("hasMore")):break
    else:raise ValueError("announcement page bound")
    return result
def filing(session,url):
    with session.get(url,timeout=(8,30),stream=True,allow_redirects=False) as r:
        r.raise_for_status()
        if r.status_code!=200:raise ValueError("not a direct filing")
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"filing.pdf";size=0
            with p.open("wb") as out:
                for chunk in r.iter_content(65536):
                    size+=len(chunk)
                    if size>8_000_000:raise ValueError("filing size limit")
                    out.write(chunk)
            raw=p.read_bytes()
            if not raw.startswith(b"%PDF"):raise ValueError("not PDF")
            text=subprocess.run(["pdftotext","-layout",str(p),"-"],capture_output=True,timeout=12,check=True).stdout.decode("utf-8","replace")
            return normalized(text),hashlib.sha256(raw).hexdigest()
def dividend(root,shard,total):
    restore(root/"prior-terms.enc",root/"prior.sqlite")
    target=defaultdict(list);counts=Counter()
    with sqlite3.connect(root/"prior.sqlite") as db:
        for c,d,ident,old in db.execute("SELECT code,ex_date,identity,original FROM evidence WHERE status='unresolved'"):
            o=json.loads(old);ann=o.get("imp_ann_date")
            if not present(ann):counts["missing_announcement_date"]+=1;continue
            if int(hashlib.sha256(ann.encode()).hexdigest()[:8],16)%total==shard:
                target[ann].append((c,d,ident,o))
    p=root/"result.sqlite";session=build_session();fail=0
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE repairs(code TEXT,ex_date TEXT,identity TEXT,status TEXT,original TEXT,replacement TEXT,source_url TEXT,source_sha256 TEXT)")
        for i,(ann,records) in enumerate(sorted(target.items(),key=lambda x:(-len(x[1]),x[0])),1):
            try:
                index={}
                for c,_,_,_ in records:
                    column={"SZ":"szse","SH":"sse","BJ":"bjse"}.get(c.rsplit(".",1)[-1],"szse")
                    if column not in index:index[column]=index_pages(session,ann,column)
                fail=0
            except Exception:
                counts["announcement_date_query_failed"]+=1;fail+=1
                if fail>=10:break
                continue
            for c,d,ident,o in records:
                counts["records_checked"]+=1
                column={"SZ":"szse","SH":"sse","BJ":"bjse"}.get(c.rsplit(".",1)[-1],"szse")
                urls=set()
                for n in index[column]:
                    title=re.sub("<[^>]+>","",html.unescape(n.get("announcementTitle","")))
                    if str(n.get("secCode",""))!=c.split(".")[0] or not TITLE.search(title):continue
                    path=n.get("adjunctUrl","");url=urljoin(STATIC,path)
                    if urlparse(url).scheme=="https" and urlparse(url).hostname=="static.cninfo.com.cn" and path.lower().endswith(".pdf"):urls.add(url)
                if len(urls)!=1:counts["no_unique_notice"]+=1;continue
                u=next(iter(urls))
                try:t,h=filing(session,u);patched=money_and_base(t,o)
                except Exception:counts["filing_read_failed"]+=1;continue
                if not patched:counts["primary_notice_not_sufficient"]+=1;continue
                k,r=patched
                if identity(r)!=identity(o) or tuple(json.loads(ident))!=identity(o):counts["identity_mismatch"]+=1;continue
                db.execute("INSERT INTO repairs VALUES(?,?,?,?,?,?,?,?)",(c,d,ident,k,json.dumps(o),json.dumps(r),u,h))
                counts["primary_"+k+"_repair"]+=1
            db.commit()
            if i%20==0:print(json.dumps({"dividend_shard":shard,"days_completed":i,"counts":dict(counts)}),flush=True)
    session.close();counts["target_rows_this_shard"]=sum(map(len,target.values()))
    persist(root,p,counts,"dividend-"+str(shard))
def selftest():
    a={"ts_code":"000001.SZ","end_date":"20131231","record_date":"20140708","ex_date":"20140709","imp_ann_date":"20140701","div_proc":"实施","cash_div_tax":None,"base_share":None,"pay_date":None}
    t="2013年度权益分派，以100000股为基数，每10股派发现金红利1.5元（含税），股权登记日2014年7月8日，除权除息日2014年7月9日，现金红利发放日2014年7月9日"
    k,b=money_and_base(normalized(t),a)
    assert k=="cash" and b["cash_div_tax"]==.15 and b["base_share"]==10
    assert money_and_base(normalized(t.replace("7月8日","7月7日")),a) is None
    assert money_and_base(normalized(t),dict(a,cash_div_tax=.1)) is None
    assert money_and_base(normalized(t),dict(a,ts_code="bad")) is None
    assert money_and_base(normalized(t+"每10股派发现金红利3元（含税）"),a) is None
    s="2013年度权益分派，以100000股为基数，不派发现金红利，每10股转增3股。股权登记日2014年7月8日，除权除息日2014年7月9日。"
    k,b=money_and_base(normalized(s),a)
    assert k=="stock_only" and b["stk_div"]==.3 and b["cash_div_tax"]==0
if __name__=="__main__":
    mode=sys.argv[1];root=Path(sys.argv[2])
    if mode=="dividend":selftest()
    if mode=="industry":industry(root)
    elif mode=="finance":finance(root)
    elif mode=="dividend":dividend(root,int(sys.argv[3]),int(sys.argv[4]))
    else:raise ValueError("unknown mode")
