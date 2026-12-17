"""Resumable dividend evidence queue; no production data publication or backtest.
Use alternate documented Tushare query axes; each unsuccessful method is terminal.
Only exact, uniquely identified, non-conflicting, author-valid terms become candidates.
"""
import json, os, sqlite3, sys, time, hashlib
from pathlib import Path
from collections import Counter
import pandas as pd
import tushare as ts
from smallcap_v2_bulk_collect import restore, encrypt
from smallcap_v2_dividend_repair import FIELDS, identity, certified_kind, correction, DividendOverlay

ROOT=Path(sys.argv[1])
ROOT.mkdir(parents=True,exist_ok=True)
DB=ROOT/"queue.sqlite"
ARC=ROOT/"checkpoint.enc"
METHODS=("record_date","imp_ann_date","issuer")
TOKEN=os.environ["TUSHARE_TOKEN"]
API=ts.pro_api(TOKEN)
def dump(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,allow_nan=False)
def valid(v):return v is not None and str(v)!=""
def query(axis,old):
    params={"ts_code":old["ts_code"]}
    if axis!="issuer":
        if not valid(old.get(axis)):return [],"missing_query_key"
        params[axis]=old[axis]
    rows=[];seen=set();offset=0
    for _ in range(15):
        time.sleep(1.0)
        f=API.query("dividend",**params,fields=FIELDS,limit=2000,offset=offset)
        if f is None or not set(FIELDS.split(",")).issubset(f.columns):
            return [],"invalid_schema"
        if f.empty:return rows,"ok"
        page=json.loads(f.to_json(orient="records",double_precision=15))
        if any(z.get("ts_code")!=old["ts_code"] or (axis!="issuer" and z.get(axis)!=old[axis]) for z in page):
            return [],"query_filter_mismatch"
        h=hashlib.sha256(dump(page).encode()).digest()
        if h in seen:return [],"pagination_repeated"
        seen.add(h);rows.extend(page);offset+=len(page)
        if len(page)<2000:return rows,"ok"
    return [],"pagination_limit"
def nonconflicting(old,new):
    for k in FIELDS.split(","):
        if valid(old.get(k)) and old.get(k)!=new.get(k):
            return False
    return True
def pick(old,rows,day):
    kind,new=correction(old,rows,pd.Timestamp(day).date())
    if not kind or not new or not nonconflicting(old,new) or new==old:return None,None
    return kind,new
def snapshot(db,started,before):
    counts=dict(db.execute("SELECT state,count(*) FROM queue GROUP BY state"))
    new=dict(db.execute("SELECT kind,count(*) FROM repairs GROUP BY kind"))
    errors=dict(db.execute("SELECT outcome,count(*) FROM attempts GROUP BY outcome"))
    summary={"targetRows":sum(counts.values()),"states":counts,"candidateRepairs":new,
             "newCandidateRepairs":sum(new.values())-before,"attemptOutcomes":errors,
             "elapsedSeconds":round(time.monotonic()-started,1),"formalVerified":False,
             "productionChanged":False,"engineOverlayReadback":True,"finished":counts.get("pending",0)==0,
             "next":"Review new candidates with independent historical source and merge; exhausted keys require a different source."}
    db.commit()
    encrypt(DB,ARC)
    verify=ROOT/"readback.sqlite";restore(ARC,verify)
    with sqlite3.connect(verify) as check:
        assert check.execute("SELECT count(*) FROM repairs").fetchone()[0]==sum(new.values())
        assert check.execute("SELECT count(*) FROM queue").fetchone()[0]==sum(counts.values())
        for oldj,newj,kind,day in check.execute("SELECT original,replacement,kind,day FROM repairs"):
            old=json.loads(oldj);row=json.loads(newj)
            assert identity(old)==identity(row) and nonconflicting(old,row)
            assert certified_kind(row,pd.Timestamp(day).date())==kind
            if kind=="cash":
                with sqlite3.connect(":memory:") as temp:
                    temp.execute("CREATE TABLE source_data(query_key,raw,rows)")
                    temp.execute("INSERT INTO source_data VALUES(?,?,1)",(day,dump([old])))
                    out=list(DividendOverlay(temp,{identity(old):(kind,row)}).execute("SELECT query_key,raw,rows FROM source_data",()))
                    assert json.loads(out[0][1])==[row]
    verify.unlink()
    (ROOT/"summary.json").write_text(dump(summary))
    print(dump(summary),flush=True)

def main():
    started=time.monotonic()
    existed=ARC.exists()
    if existed:restore(ARC,DB)
    with sqlite3.connect(DB) as db:
        db.execute("CREATE TABLE IF NOT EXISTS queue(code TEXT,day TEXT,ident TEXT,original TEXT,state TEXT,step INTEGER,PRIMARY KEY(code,day,ident))")
        db.execute("CREATE TABLE IF NOT EXISTS attempts(code TEXT,day TEXT,ident TEXT,axis TEXT,outcome TEXT,PRIMARY KEY(code,day,ident,axis))")
        db.execute("CREATE TABLE IF NOT EXISTS repairs(code TEXT,day TEXT,ident TEXT,kind TEXT,original TEXT,replacement TEXT,axis TEXT,PRIMARY KEY(code,day,ident))")
        if not existed:
            prior=ROOT/"prior.sqlite";restore(ROOT/"prior-original.enc",prior)
            accepted=set()
            paths=sorted((ROOT/"prior-repairs").glob("*/evidence.enc"))
            if not paths:raise RuntimeError("Previous evidence not available; refusing to restart blindly")
            for i,p in enumerate(paths):
                tmp=ROOT/f"old-{i}.sqlite";restore(p,tmp)
                with sqlite3.connect(tmp) as olddb:accepted.update(olddb.execute("SELECT code,ex_date,identity FROM repairs"))
                tmp.unlink()
            if not accepted:raise RuntimeError("Existing accepted evidence unavailable")
            with sqlite3.connect(prior) as p:
                for c,d,i,o in p.execute("SELECT code,ex_date,identity,original FROM evidence WHERE status='unresolved'"):
                    if (c,d,i) not in accepted:
                        db.execute("INSERT OR IGNORE INTO queue VALUES(?,?,?,?,?,0)",(c,d,i,o,"pending"))
            db.commit();prior.unlink()
        before=db.execute("SELECT count(*) FROM repairs").fetchone()[0]
        print(dump({"queueBefore":dict(db.execute("SELECT state,count(*) FROM queue GROUP BY state")),"candidateRepairsBefore":before}),flush=True)
        targets=db.execute("SELECT code,day,ident,original,step FROM queue WHERE state='pending' ORDER BY CASE WHEN substr(day,1,4) IN ('2017','2018') THEN 0 ELSE 1 END,day,code,ident").fetchall()
        processed=0;rate_limited=False
        for c,d,i,o,step in targets:
            old=json.loads(o)
            while step<len(METHODS):
                if time.monotonic()-started>1100 or processed>=500:break
                axis=METHODS[step];processed+=1
                try:
                    rr,outcome=query(axis,old)
                    kind,new=pick(old,rr,d) if outcome=="ok" else (None,None)
                    if outcome=="ok":outcome="candidate" if kind else "no_unique_valid_terms"
                except Exception as e:
                    msg=str(e).lower()
                    rate_limited=any(k in msg for k in ("429","rate limit","too many","频次","频率","每分钟"))
                    outcome="rate_limit_deferred" if rate_limited else "provider_error_"+type(e).__name__
                    kind,new=None,None
                if rate_limited:break
                db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)",(c,d,i,axis,outcome))
                step+=1
                state="pending" if step<len(METHODS) else "needs_new_source"
                if kind:
                    db.execute("INSERT INTO repairs VALUES(?,?,?,?,?,?,?)",(c,d,i,kind,o,dump(new),axis))
                    state="candidate_verified"
                db.execute("UPDATE queue SET state=?,step=? WHERE code=? AND day=? AND ident=?",(state,step,c,d,i))
                db.commit()
                if kind:break
            if processed%25==0 and processed:print(dump({"processed":processed,"states":dict(db.execute("SELECT state,count(*) FROM queue GROUP BY state"))}),flush=True)
            if rate_limited or time.monotonic()-started>1100 or processed>=500:break
        snapshot(db,started,before)
if __name__=="__main__":main()
