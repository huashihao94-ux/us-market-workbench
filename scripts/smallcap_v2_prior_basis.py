"""Build exact pre-window adjusted quote and capitalization states once for all years."""
from collections import defaultdict
from pathlib import Path
import itertools,json,sqlite3,sys
from smallcap_v2_bulk_collect import restore
from smallcap_v2_2024_minimal_research import historical_listings,active_listing_start,canonical_values,lift,metadata,keyed
from smallcap_v2_full_history_research import window,seal
from smallcap_v2_warmup import positive

def main(root,out):
    meta=metadata(root);listing=historical_listings(meta)
    pending=[(window(y)[0],str(y)) for y in range(2013,2027)]
    caps={};basis={};seen={};years={};checked=0
    def capture(low,y):
        years[y]={"windowStart":low,"caps":caps.copy(),"basis":basis.copy(),"bseSeen":seen.copy()}
        print(json.dumps({"priorWindowBasis":{"year":y,"windowStart":low,"capCodes":len(caps),"quoteCodes":len(basis)}}),flush=True)
    for arc in sorted(root.glob("market-*.enc")):
        if not pending:break
        p=arc.with_suffix(".sqlite");restore(arc,p)
        with sqlite3.connect(p) as db:
            sql="SELECT query_key,endpoint,raw,rows FROM source_data WHERE endpoint IN ('daily','daily_basic','adj_factor') ORDER BY query_key,endpoint"
            for d,g in itertools.groupby(db.execute(sql),key=lambda x:x[0]):
                while pending and d>=pending[0][0]:
                    lo,y=pending.pop(0);capture(lo,y)
                if not pending:break
                parts={ep:keyed(raw,n,d) for _,ep,raw,n in g}
                if set(parts)!={"daily","daily_basic","adj_factor"}:raise ValueError("incomplete prior basis date")
                pc={c:r["close"] for c,r in parts["daily"].items() if positive(r.get("close")) and positive(r.get("vol")) and active_listing_start(listing,c,d) is not None}
                fa={c:r["adj_factor"] for c,r in parts["adj_factor"].items() if positive(r.get("adj_factor"))}
                for c in pc:
                    if c.endswith(".BJ"):seen.setdefault(lift(c),d)
                for c,v in canonical_values({c:v*fa[c] for c,v in pc.items() if c in fa}).items():
                    basis[c]=(d,v,active_listing_start(listing,c,d))
                mc={c:float(r["total_mv"])*10000 for c,r in parts["daily_basic"].items() if positive(r.get("total_mv")) and active_listing_start(listing,c,d) is not None}
                for c,v in canonical_values(mc).items():caps[c]=(d,v)
                checked+=1
        p.unlink()
    if pending:raise ValueError("history seed input ends too early")
    seal(out,{"kind":"prior-window-bases","years":years})
    print(json.dumps({"priorWindowBasisComplete":{"years":len(years),"priorDatesScanned":checked,"formal":False}}),flush=True)
if __name__=="__main__":main(Path(sys.argv[1]),Path(sys.argv[2]))
