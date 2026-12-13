"""Produce a private, explicitly preliminary latest-month research selection.
No raw licensed records are exported. Not a certified strategy or trading signal.
"""
import pathlib,sys,json,math,datetime,statistics,re
import duckdb
from sharadar_private_read import restore,encrypt_output

def num(v):
    try:
        x=float(v)
        return x if math.isfinite(x) else None
    except (TypeError,ValueError):return None
def positive(v):return v is not None and v>0
def capped(rows):
    if len(rows)!=10:raise ValueError("insufficient candidates")
    free=list(rows);left=1.;out=[]
    while free:
        total=sum(1/r["vol"] for r in free)
        cap=[r for r in free if left/r["vol"]/total>0.25+1e-12]
        if not cap:
            out.extend(dict(ticker=r["ticker"],weight=left/r["vol"]/total) for r in free);break
        for r in cap:
            out.append(dict(ticker=r["ticker"],weight=.25));left-=.25
        free=[r for r in free if r not in cap]
    if abs(sum(r["weight"] for r in out)-1)>1e-8:raise ValueError("weight integrity")
    return out
def ranks(pool,key):
    a=sorted((r for r in pool if positive(r[key])),key=lambda r:1/r[key])
    i=0
    while i<len(a):
        j=i+1
        while j<len(a) and a[i][key]==a[j][key]:j+=1
        for r in a[i:j]:r["ranks"].append((i+j-1)/2/(len(a)-1) if len(a)>1 else .5)
        i=j
def main():
    root=pathlib.Path(sys.argv[1]);restore(root/"joined.enc",root/"joined.parquet")
    db=duckdb.connect()
    q=str(root/"joined.parquet").replace("'","''")
    db.execute(f"CREATE VIEW joined AS SELECT * FROM read_parquet('{q}')")
    asof=db.execute("SELECT max(date) FROM joined WHERE date<'2026-12-01'").fetchone()[0]
    cur=db.execute("SELECT * FROM joined WHERE date=?",[asof]);cols=[d[0] for d in cur.description]
    rows=[dict(zip(cols,r)) for r in cur.fetchall()]
    # Current metadata and the existing monthly feature extract do not establish historical identity.
    # Treat current domestic common classification only as a provisional screening universe.
    basic=[]
    for r in rows:
        r["cap"]=num(r.get("marketcap"))
        if r.get("category") not in ("Domestic Common Stock","Domestic Common Stock Primary Class") or not positive(r["cap"]):continue
        if not r.get("permaticker") or re.search(r"\bLP\.?$",str(r.get("name","")).strip(),re.I):continue
        if str(r.get("isdelisted","")).upper() not in ("N","NO"):continue
        basic.append(r)
    ny=sorted(r["cap"] for r in basic if r.get("exchange")=="NYSE")
    if len(ny)<100:raise ValueError("NYSE universe insufficient")
    p=(len(ny)-1)*.7;i=int(p);cut=ny[i]+(ny[min(i+1,len(ny)-1)]-ny[i])*(p-i)
    pool=[]
    day=datetime.date.fromisoformat(asof)
    for r in basic:
        if r["cap"]<cut or r["n20"]!=20 or (num(r["average_dollar_volume20"]) or 0)<5e6:continue
        if not positive(num(r["quarter_profit"])) or not positive(num(r["ttm_profit"])):continue
        try:
            if any(not 0<=(day-datetime.date.fromisoformat(r[k])).days<=270 for k in ("quarter_filing","ttm_filing")):continue
        except (ValueError,TypeError):continue
        vol=num(r["raw_daily_vol252"])
        if r["return_count252"]<126 or r["extreme_returns252"] or not positive(vol):continue
        r["vol"]=vol;r["mom"]=num(r["momentum_12_1_unchecked"]);r["ranks"]=[]
        for k in ("pe","pb","ps","evebitda"):r[k]=num(r[k])
        pool.append(r)
    if len({r["permaticker"] for r in pool})!=len(pool):raise ValueError("ambiguous security identity")
    for k in ("pe","pb","ps","evebitda"):ranks(pool,k)
    value=sorted((r for r in pool if len(r["ranks"])==4),key=lambda r:(-statistics.mean(r["ranks"]),r["ticker"]))[:10]
    # Require every monthly endpoint and reject extreme monthly moves. The lookup
    # is confined to the selected candidate set and uses existing encrypted data.
    eligible=[]
    for r in pool:
        if r["mom"] is None:continue
        prices=[num(x[0]) for x in db.execute("SELECT adj FROM joined WHERE ticker=? AND month>=strftime(strptime(?,'%Y-%m')-INTERVAL 12 MONTH,'%Y-%m') AND month<strftime(strptime(?,'%Y-%m'),'%Y-%m') ORDER BY month",[r["ticker"],r["month"],r["month"]]).fetchall()]
        if len(prices)!=12 or not all(positive(v) for v in prices) or any(abs(b/a-1)>25 for a,b in zip(prices,prices[1:])):continue
        eligible.append(r)
    momentum=sorted(eligible,key=lambda r:(-r["mom"],r["ticker"]))[:10]
    low=[];seen=set()
    for r in sorted(pool,key=lambda r:(r["vol"],r["ticker"])):
        industry=r.get("famaindustry")
        if not industry or industry in seen or r["zero_returns252"]>r["return_count252"]/2:continue
        seen.add(industry);low.append(r)
        if len(low)==10:break
    legs={k:capped(v) for k,v in (("value",value),("momentum",momentum),("lowvol",low))}
    # Derived selections and weights only, never source prices, multiples, or financial rows.
    result={"version":1,"stage":"preliminary_research","asOf":asof,"source":"Sharadar","poolCount":len(pool),"legs":legs,
        "warnings":["Current snapshot metadata and preliminary screening; no historical identity/primary class or PIT completeness certification.","Latest month only; no validated backtest or actual trading recommendation."]}
    f=root/"preview.json";f.write_text(json.dumps(result,allow_nan=False))
    target=pathlib.Path(sys.argv[2]);encrypt_output(f,target);f.unlink()
    print(json.dumps({"stage":result["stage"],"asOf":asof,"poolCount":len(pool),"legCounts":{k:len(v) for k,v in legs.items()},"historicalBacktestVerified":False}))
if __name__=="__main__":
    try:main()
    except Exception as e:
        print(json.dumps({"state":"failed","error_type":type(e).__name__}))
        sys.exit(1)
