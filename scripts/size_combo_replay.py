"""Sequential real-data size-combo replay. One small reference and one 30-stock account.
Only encrypted checkpoints and aggregate public metrics are produced.
"""
import argparse,os,sys,json,sqlite3,hashlib,pickle,zlib,math
from collections import defaultdict,deque
from pathlib import Path
from decimal import Decimal,ROUND_HALF_UP
import numpy as np
import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_2024_minimal_research import shard,metadata,lift,historical_listings,active_listing_start,canonical_values
from smallcap_v2_bulk_collect import restore,bulk_query
from smallcap_v2_halt_fixed_roster import classify
from size_combo_pit import Reports
from size_combo_sample import monthly_signals,get_dividends,st_set
from size_combo_core import Account,downside_beta,large_scores,choose,metrics

MARKET=("2002-2006","2007-2013","2014-2016","2017-2021","2022-2026")
FIN=("2002-2006","2007-2011","2012-2016","2017-2021","2022-2026")
EXEC=("2014-2016","2017-2021","2022-2026")
AUTHORS_SMALL=("000913","603689","002616","002479","603600","600351","603153","601518","605050","603967","000411","002758","300470","600300","601968","001218","603408","600526","603018","603214")
AUTHORS_LARGE=("601857","601088","601398","601998","000333","600938","600036","002415","600941","601728")

def pos(x):return x is not None and math.isfinite(float(x)) and float(x)>0
def rounded(x):return float(Decimal(str(x)).quantize(Decimal(".01"),rounding=ROUND_HALF_UP))

def limit_rate(c,d,st):
    if c.startswith("688") and d>="20190722":return .20
    if c.startswith(("300","301")) and d>="20200824":return .20
    if c.endswith(".BJ"):return .30
    return .05 if c in st else .10

def statekey():return hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
def save(path,state):
    nonce=os.urandom(12)
    raw=zlib.compress(pickle.dumps(state,protocol=5),level=2)
    temp=path.with_suffix(".tmp")
    temp.write_bytes(nonce+AESGCM(statekey()).encrypt(nonce,raw,b"size-combo-checkpoint-v1"));temp.replace(path)
def load(path):
    data=path.read_bytes()
    return pickle.loads(zlib.decompress(AESGCM(statekey()).decrypt(data[:12],data[12:],b"size-combo-checkpoint-v1")))

def stream(market,start,end):
    cur=market.execute("SELECT endpoint,query_key,raw FROM raw_source_data WHERE endpoint IN ('daily','adj_factor','daily_basic') AND query_key BETWEEN ? AND ? ORDER BY query_key,endpoint",(start,end))
    current=None;parts={}
    for ep,d,raw in cur:
        if current is not None and current!=d:
            if len(parts)!=3:raise ValueError("Incomplete market date "+current)
            yield current,parts;parts={}
        current=d
        if ep in parts:raise ValueError("Duplicate market partition "+d)
        parts[ep]=json.loads(raw)
    if current:
        if len(parts)!=3:raise ValueError("Incomplete last market date "+current)
        yield current,parts

class TradingSource:
    def __init__(self,db,cache):
        self.db=db;self.cache=cache;self.token=os.environ["TUSHARE_TOKEN"];self.queries=0
    def read(self,ep,d):
        row=self.db.execute("SELECT raw FROM raw_source_data WHERE endpoint=? AND query_key=?",(ep,d)).fetchone() if ep!="stock_st" else None
        if row:return json.loads(row[0])
        row=self.cache.get((ep,d))
        if row is not None:return row
        fields={"stk_limit":"ts_code,trade_date,up_limit,down_limit","suspend_d":"ts_code,trade_date,suspend_timing,suspend_type","stock_st":"ts_code,trade_date,type,type_name"}[ep]
        f=bulk_query(self.token,ep,trade_date=d,fields=fields)
        self.queries+=1
        if not f.empty and not f.trade_date.astype(str).eq(d).all():raise ValueError("Unexpected trading state dates "+d)
        if ep=="stk_limit" and not f.empty and f.ts_code.duplicated().any():raise ValueError("Duplicate official limit observations "+d)
        if ep=="stock_st" and (f.empty or len(f)>=1000):raise ValueError("Missing or capped ST observation "+d)
        obj=json.loads(f.to_json(orient="records"));self.cache[(ep,d)]=obj
        return obj
    def marks(self,names,day,qr,returns):
        buy={};sell={}
        tradable={c for c in names if c in qr}
        if not tradable or day in ("20160104","20160107"):return buy,sell
        limits={lift(x["ts_code"]):x for x in self.read("stk_limit",day) if lift(x["ts_code"]) in tradable}
        suspended=defaultdict(list)
        for x in self.read("suspend_d",day):
            if lift(x["ts_code"]) in tradable:suspended[lift(x["ts_code"])].append(x)
        daily_st=None
        for c in tradable:
            if c in suspended and classify(suspended[c]) not in {"same_day_resume","intraday_end_before_close"}:continue
            close=float(qr[c]["close"]);pc=qr[c].get("pre_close")
            up,down=limits.get(c,{}).get("up_limit"),limits.get(c,{}).get("down_limit")
            if not(pos(up) and pos(down)):
                if not pos(pc):raise ValueError("No applicable pre-close/limit for ordered security on "+day)
                if daily_st is None:daily_st={lift(r["ts_code"]) for r in self.read("stock_st",day)}
                band=limit_rate(c,day,daily_st)
                if not pos(up):up=rounded(float(pc)*(1+band))
                if not pos(down):down=rounded(float(pc)*(1-band))
            r=returns.get(c,np.nan)
            buy[c]=close<float(up)-.0049 and np.isfinite(r) and r<=.1+1e-12
            sell[c]=close>float(down)+.0049
        return buy,sell

def yearly(rows):
    result={};base=1.
    for y in sorted({r["date"][:4] for r in rows}):
        seq=[r for r in rows if r["date"].startswith(y)]
        a=np.array([base,*[r["nav"] for r in seq]])
        result[y]={"return":a[-1]/base-1,"max_drawdown":float((a/np.maximum.accumulate(a)-1).min()),"sessions":len(seq)}
        base=a[-1]
    return result

def main(root,end):
    market=shard(root,"market",MARKET+(("2026-tail",) if (root/"market-2026-tail.enc").exists() else ()));fin=shard(root,"finance",FIN);div=shard(root,"dividend",FIN)
    ex=shard(root,"execution",EXEC);meta=metadata(root);listing=historical_listings(meta)
    bal=root/"size-combo-balance.sqlite";restore(root/"size-combo-balance.enc",bal)
    reports=Reports(fin,sqlite3.connect(bal),lift)
    st=json.loads((root/"st-monthends.json").read_text())
    calendar=set(d for d, in market.execute("SELECT query_key FROM raw_source_data WHERE endpoint='daily' AND query_key<=? ORDER BY query_key",(end,)))
    dates=sorted(calendar)
    if not dates or dates[-1]!=end:raise ValueError("End date unavailable "+end)
    if "20080229" not in calendar or "20140102" not in calendar:raise ValueError("Initial reference or official trading session unavailable")
    next_day={a:b for a,b in zip(dates,dates[1:])}
    lastmonth={d[:6]:d for d in dates}
    delists=defaultdict(list)
    import bisect
    for c,spans in listing.items():
        for a,b in spans:
            if b:
                i=bisect.bisect_left(dates,b)
                if i<len(dates):delists[dates[i]].append(c)
    path=root/"size-combo-replay-checkpoint.enc"
    if path.exists():s=load(path);print("Resumed after",s["day"],flush=True)
    else:s={"day":"","caps":{},"prior":{},"hist":deque(maxlen=310),"ref":Account(),"full":Account(),
            "refrows":[],"rows":[],"signals":[],"pending":None,"execCache":{},"check":{}}
    trading=TradingSource(ex,s["execCache"])
    start=next_day.get(s["day"],dates[0]) if s["day"] else dates[0]
    # The earliest archived observations seed last-valid cap/quote. Only 310 sessions retained.
    for d,parts in stream(market,start,end):
        if s["day"] and d<=s["day"]:continue
        active=lambda c:active_listing_start(listing,c,d)
        factors={r["ts_code"]:float(r["adj_factor"]) for r in parts["adj_factor"] if pos(r.get("adj_factor"))}
        raw={r["ts_code"]:r for r in parts["daily"] if pos(r.get("vol")) and pos(r.get("close")) and r["ts_code"] in factors and active(r["ts_code"]) is not None}
        adjusted=canonical_values({c:float(r["close"])*factors[c] for c,r in raw.items()})
        qr=canonical_values(raw)
        rets={}
        for c,v in adjusted.items():
            startlist=active(c);prev=s["prior"].get(c)
            if prev and prev[1]==startlist:rets[c]=v/prev[0]-1
            s["prior"][c]=(v,startlist)
        for c,v in canonical_values({r["ts_code"]:float(r["total_mv"])*10000 for r in parts["daily_basic"] if pos(r.get("total_mv")) and active(r["ts_code"]) is not None}).items():s["caps"][c]=v
        if d>="20070101":s["hist"].append((d,rets,adjusted))
        if d>="20080303":
            pending=s["pending"]
            new_ref=pending["small"] if pending and pending["execution"]==d else None
            new_full=pending["full"] if pending and pending["execution"]==d else None
            if d=="20140102":s["ref"]=Account()
            targets=set(s["ref"].buy)|set(s["ref"].sell)|set(s["full"].buy)|set(s["full"].sell)
            if new_ref is not None:targets|=set(new_ref)|set(s["ref"].h)
            if new_full is not None:targets|=set(new_full)|set(s["full"].h)
            buy,sell=trading.marks(targets,d,qr,rets)
            s["refrows"].append(s["ref"].step(d,rets,buy,sell,delists[d],new_ref))
            if d>="20140102":s["rows"].append(s["full"].step(d,rets,buy,sell,delists[d],new_full))
            if pending and pending["execution"]==d:s["pending"]=None
        if d>="20080229" and d==lastmonth[d[:6]] and d[:6]<="202611":
            if not next_day.get(d):raise ValueError("Missing next trading session")
            daily=pd.DataFrame.from_dict({a:b for a,b,c in s["hist"]},orient="index",dtype=float).reindex(index=[a for a,b,c in s["hist"]])
            prices=pd.DataFrame.from_dict({a:c for a,b,c in s["hist"]},orient="index",dtype=float)
            ranked,large,small,counts=monthly_signals(meta,s["caps"],daily,prices,reports,get_dividends(div,d),st,d,next_day[d])
            combined=None
            if d>="20131231":
                ref=pd.Series({r["date"]:r["daily_return"] for r in s["refrows"][-252:]},dtype=float)
                large["beta"]=large.code.map({c:downside_beta(ref,daily[c].reindex(ref.index)) if c in daily else np.nan for c in large.code})
                lr=large_scores(large);combined=choose(ranked,lr)
                if combined[:20]!=small:raise AssertionError("Small roster changed by addition of large")
                if d=="20261130":
                    q=ranked.loc[ranked.code.eq("000913.SZ")]
                    china=lr.loc[lr.code.eq("600941.SH")]
                    s["check"]={**counts,"smallOverlap":len({c[:6] for c in small}&set(AUTHORS_SMALL)),
                       "largeOverlap":len({c[:6] for c in combined[20:]}&set(AUTHORS_LARGE)),
                       "largeScored":len(lr),"qianjiangScore":float(q.score.iloc[0]) if not q.empty else None,
                       "chinaMobileBeta":float(china.beta.iloc[0]) if not china.empty else None}
            s["pending"]={"execution":next_day[d],"small":small,"full":combined}
            s["signals"].append({"date":d,"small":small,"full":combined})
            print(json.dumps({"completedSignal":d,"small":len(small),"large":len(combined)-20 if combined else 0,"newSourceQueries":trading.queries,**counts}),flush=True)
        s["day"]=d
        # Save completed quarter boundaries so failures cannot discard an entire year.
        if d==lastmonth[d[:6]] and d[4:6] in {"03","06","09","12"}:save(path,s)
    save(path,s)
    if s["rows"]:
        rows=s["rows"];cut=[r for r in rows if r["date"]<="20261127"]
        report={"end":end,"formalSignals":sum(x["full"] is not None for x in s["signals"]),
                "referenceSignals":len(s["signals"]),"sessions":len(rows),"firstDay":rows[0],
                "full":metrics(rows),"yearly":yearly(rows),"commonCutoff":metrics(cut) if cut else None,"commonCutoffEnd":cut[-1]["date"] if cut else None,"commonCutoffYearly":yearly(cut) if cut else None,
                "authorSample":s["check"],"newExecutionQueries":trading.queries,
                "scope":"independent replay from source data; original provider versions not independently certified"}
        Path("size-combo-replay-result.json").write_text(json.dumps(report,ensure_ascii=False,allow_nan=False,indent=2))
        print(json.dumps(report,ensure_ascii=False,allow_nan=False),flush=True)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--end",default="20261218");a=p.parse_args();main(Path(a.root).resolve(),a.end)
