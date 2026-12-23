"""Compare the production HTML's ledger functions against synthetic author-guide fixtures.

The fixtures contain author-appendix expected values only (no vendor data).
No browser, API request, history collection or licensed prices are needed.
"""
import argparse, base64, gzip, json, math, re, subprocess
from datetime import date,timedelta
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def cases():
    # Synthetic deterministic prices, with different volatility and negative/cross correlations.
    ad=[str(date(2022,10,3)+timedelta(days=i)) for i in range(470) if (date(2022,10,3)+timedelta(days=i)).weekday()<5]
    ud=[str(date(2021,1,1)+timedelta(weeks=i)) for i in range(122)]
    def series(n):
        arr=[[100.],[90.],[110.]]
        for i in range(1,n):
            for j,p in enumerate(arr):
                p.append(p[-1]*(1+.0005*(j+1)+.006*(j+1)*math.sin(i*.75+j)+.002*math.cos(i*.17-j)))
        return arr
    a,u=series(len(ad)),series(len(ud)); rf=[0.0003+0.00015*math.sin(i*.11) for i in range(len(ud))]
    spy=[p for p in u[0]];results=[]
    for reb in "MQYN":
        for mode in ("fixed","inverse"):
            for fee in (0,.0001,.0003,.0005,.001):
                results.append(dict(m="A",id=f"A-{reb}-{mode}-{fee}",days=ad,p=a,w=[.4,.27,.13],start=75,reb=reb,mode=mode,fee=fee))
        for i,w in enumerate(([.5,.3,.2],[.3,.3,.0],[.6,.2,.1],[.15,.25,.35],[.8,.1,.1],[.2,.2,.2],[.5003,.5002,0])):
            indices=[j for j,x in enumerate(w) if x>0]
            results.append(dict(m="US",id=f"US-{reb}-{i}",days=ud,p=[u[j] for j in indices],w=[w[j] for j in indices],rf=rf,spy=spy,reb=reb))
    return results

def production_js():
    wrapper=(ROOT/"etf.html").read_text()
    embedded=json.loads(re.search(r"const pages=(\[.*?\]);const \$",wrapper,re.S)[1])
    a,u=(base64.b64decode(x).decode() for x in embedded)
    # These functions are the exact shared functions used by the private renderer.
    # It replaces only data and UI handling, not these ledger/statistics functions.
    aa=a[a.index("const sum=a=>"):a.index("const $=id=>")]
    uu="const "+u[u.index("sum=a=>"):u.index(";let year=")]+";"
    uu+=u[u.index("function sim("):u.index("function eligible(")]
    return """
const fs=require('fs');const cases=JSON.parse(fs.readFileSync(0,'utf8'));
const A=(()=>{"""+aa+""";return {simulate,stats}})();
const US=(()=>{"""+uu+""";return {sim,metrics}})();
const actual=cases.map(c=>{
 if(c.m==='A'){
  const account=A.simulate(c.days,c.p,c.w,c.start,c.reb,c.mode,c.fee);
  return {id:c.id,account,stats:A.stats(account.nav,c.days.slice(c.start),c.p[0].slice(c.start))};
 }
 const nav=US.sim(c.days,c.p,c.rf,c.w,c.reb);
 return {id:c.id,nav,stats:US.metrics(nav,c.days,c.rf,c.spy)};
});
process.stdout.write(JSON.stringify(actual));
"""
def run_production(inputs):
    return json.loads(subprocess.run(["node","-e",production_js()],input=json.dumps(inputs),text=True,capture_output=True,check=True).stdout)

def compare(expected,actual,path="",stats=None):
    if stats is None:stats={"numbers":0,"maxAbs":0.}
    if isinstance(expected,dict):
        assert expected.keys()==actual.keys(),path
        for k,v in expected.items():compare(v,actual[k],path+"."+k,stats)
    elif isinstance(expected,list):
        assert len(expected)==len(actual),path
        for i,(x,y) in enumerate(zip(expected,actual)):compare(x,y,f"{path}[{i}]",stats)
    elif isinstance(expected,(int,float)) and not isinstance(expected,bool):
        assert isinstance(actual,(int,float)) and math.isclose(expected,actual,rel_tol=1e-8,abs_tol=1e-8),(path,expected,actual)
        stats["numbers"]+=1;stats["maxAbs"]=max(stats["maxAbs"],abs(expected-actual))
    else:assert expected==actual,(path,expected,actual)
    return stats

def main():
    expected=json.loads(gzip.decompress(base64.b64decode((ROOT/"scripts/etf_author_ledger_expected.b64").read_text())))
    inputs=cases()
    actual=run_production(inputs)
    counters={}
    for c,x,y in zip(inputs,expected,actual):
        d=counters.setdefault(c["m"],{"groups":0,"numbers":0,"maxAbs":0.})
        compare(x,y,c["id"],d);d["groups"]+=1
    assert counters["A"]["groups"]==40 and counters["US"]["groups"]==28
    print(json.dumps({"fixtureKind":"deterministic synthetic inputs against guide appendix reference","results":counters,"passed":True},indent=2))
if __name__=="__main__":main()
