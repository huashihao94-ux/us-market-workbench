"""2014 diagnostic: isolate pool before finance, factor scoring and sizing."""
import json
from pathlib import Path
import sys
import pandas as pd
from smallcap_v2_2014_sina_benchmark import month_groups
from smallcap_v2_jan2014_pilot import SIGNAL
from smallcap_v2_offline_audit import archived_universe_smoke
from smallcap_v2_warmup import archive_windows, open_shards, listing_payload

def main(root):
    market=open_shards(root,"market","market_2014")
    meta=root/"metadata.enc.json"
    listing=listing_payload(meta)
    stamp=SIGNAL
    first=last=1.
    months=month_groups(market)
    coverage=[]
    for days in months:
        pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
        codes=set(pool.code)
        since=(pd.Timestamp(stamp)-pd.DateOffset(months=3)).strftime("%Y%m%d")
        returns={}
        for name,entry in (("firstClose",days[0]),("priorClose",stamp)):
            values,_=archive_windows(market,codes,entry,days[-1],since,days)
            values.update({x["ts_code"]:-1. for x in listing if x["ts_code"] in codes
                           and entry<(x.get("delist_date") or "")<=days[-1]})
            returns[name]=values
        same=returns["firstClose"].keys() & returns["priorClose"].keys()
        if not same:
            raise ValueError("no common historical stocks")
        mean={k:sum(v[c] for c in sorted(same))/len(same) for k,v in returns.items()}
        first*=1+mean["firstClose"]
        last*=1+mean["priorClose"]
        row={"signal":stamp,"entry":days[0],"end":days[-1],"members":len(codes),
             "commonReturns":len(same),"omittedFromPair":len(codes)-len(same),
             "firstCloseOnly":len(returns["firstClose"])-len(same),
             "priorCloseOnly":len(returns["priorClose"])-len(same),
             "equalWeight":mean}
        coverage.append(row)
        print(json.dumps({"poolDateBridgeMonth":row}),flush=True)
        stamp=days[-1]
    print(json.dumps({"pool2014DateBridge":{"sessions":sum(map(len,months)),"months":len(coverage),
      "commonUniverseFirstCloseAnnual":first-1,"commonUniversePriorCloseAnnual":last-1,"dateConventionDifferencePoints":100*(last-first),"authorNoFeeEqualWeight":.612,
      "portfolioReplicationClaim":False,"label":"equal-weight observed member labels, excludes unresolved dates/shares, no execution guard or fees",
      "coverage":coverage}}),flush=True)
if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
