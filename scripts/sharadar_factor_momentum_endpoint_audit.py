"""Audit the US momentum score against explicit calendar month endpoints.
Private input archives; aggregate counts only. Does not change the author rules.
"""
import collections, datetime, json, math, pathlib, sys
import duckdb
from sharadar_private_read import restore, attach
from sharadar_factor_preview import num, positive
from sharadar_factor_replay import monthindex, select

def endpoint_score(history, ticker, m):
    prices=[history.get((ticker,i)) for i in range(m-12,m)]
    if not all(positive(v) and math.isfinite(v) for v in prices):
        return None
    if any(abs(y/x-1)>25 for x,y in zip(prices,prices[1:])):
        return None
    return prices[-1]/prices[0]-1

def test():
    h={("A",i):float(i+1) for i in range(12)}
    assert math.isclose(endpoint_score(h,"A",12),11.)
    h["A",12]=999999. # current month must be ignored
    assert math.isclose(endpoint_score(h,"A",12),11.)
    del h["A",4]
    assert endpoint_score(h,"A",12) is None
    h["A",4]=1000.
    assert endpoint_score(h,"A",12) is None

def main():
    test()
    root=pathlib.Path(sys.argv[1])
    restore(root/"joined.enc", root/"joined.parquet")
    db=duckdb.connect()
    db.execute("SET memory_limit='3GB'")
    db.execute("SET threads=2")
    p=str(root/"joined.parquet").replace("'","''")
    db.execute(f"CREATE VIEW joined AS SELECT * FROM read_parquet('{p}')")
    for t in ("stocks","funds"): attach(db,root,t)
    history={(t,monthindex(m)):num(v) for t,m,v in db.execute("SELECT ticker,month,adj FROM joined").fetchall()}
    warm=db.execute("""WITH ends AS (
        SELECT substr(date,1,7) AS m,max(date) AS d FROM funds
        WHERE ticker='SPY' AND date BETWEEN '1998-01-01' AND '1999-11-30' GROUP BY 1
      ) SELECT s.ticker,e.m,try_cast(s.closeadj AS DOUBLE)
      FROM stocks s JOIN ends e ON s.date=e.d
      QUALIFY count(*) OVER(PARTITION BY s.ticker,e.m)=1""").fetchall()
    for t,m,v in warm:
        v=num(v)
        if positive(v):history[t,monthindex(m)]=v
    counts=collections.Counter()
    per_year=collections.defaultdict(collections.Counter)
    dates=db.execute("SELECT DISTINCT month,date FROM joined WHERE month BETWEEN '2000-06' AND '2026-05' ORDER BY month").fetchall()
    for signal,asof in dates:
        m=monthindex(signal); year=signal[:4]
        cur=db.execute("SELECT * FROM joined WHERE month=?",[signal])
        cols=[d[0] for d in cur.description]
        rows=[dict(zip(cols,r)) for r in cur.fetchall()]
        corrected=[]
        for r in rows:
            expected=endpoint_score(history,r["ticker"],m)
            old=num(r["momentum_12_1_unchecked"])
            x=dict(r)
            if expected is not None:
                counts["valid_endpoint_rows"]+=1
                if old is None or not math.isclose(old,expected,rel_tol=1e-8,abs_tol=1e-10):
                    counts["stored_score_mismatch_rows"]+=1
                    per_year[year]["stored_score_mismatch_rows"]+=1
                x["momentum_12_1_unchecked"]=expected
            corrected.append(x)
        a=select([dict(r) for r in rows],history,asof)
        b=select(corrected,history,asof)
        counts["months_checked"]+=1
        a_ids={str(h["permaticker"]):h["weight"] for h in a["momentum"]}
        b_ids={str(h["permaticker"]):h["weight"] for h in b["momentum"]}
        if set(a_ids)!=set(b_ids):
            counts["months_changed_momentum_selection"]+=1
            per_year[year]["months_changed_momentum_selection"]+=1
        elif any(not math.isclose(a_ids[k],b_ids[k],abs_tol=1e-10) for k in a_ids):
            counts["months_changed_momentum_weights"]+=1
        assert a["value"]==b["value"] and a["lowvol"]==b["lowvol"], "unrelated legs changed"
    db.close()
    assert counts["months_checked"]==312, counts["months_checked"]
    keys=("months_checked","valid_endpoint_rows","stored_score_mismatch_rows","months_changed_momentum_selection","months_changed_momentum_weights")
    print(json.dumps({"audit":"calendar_12_1_endpoint_consistency","counts":{k:counts[k] for k in keys},"by_signal_year":{y:dict(c) for y,c in sorted(per_year.items())},"production_changed":False}))
if __name__=="__main__":
    if sys.argv[1:]==["--test"]: test(); print("endpoint tests passed")
    else: main()
