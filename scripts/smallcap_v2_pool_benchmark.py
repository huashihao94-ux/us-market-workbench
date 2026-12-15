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
    wealth=1.
    months=month_groups(market)
    coverage=[]
    for days in months:
        pool=archived_universe_smoke(market,meta,mark=stamp,for_candidates=True)
        codes=set(pool.code)
        since=(pd.Timestamp(stamp)-pd.DateOffset(months=3)).strftime("%Y%m%d")
        values,gaps=archive_windows(market,codes,days[0],days[-1],since,days)
        values.update({x["ts_code"]:-1. for x in listing if x["ts_code"] in codes
                       and days[0]<(x.get("delist_date") or "")<=days[-1]})
        if not values or set(values)-codes:
            raise ValueError("empty or extraneous small-pool observations")
        observed=sum(values.values())/len(values)
        wealth*=1+observed
        row={"signal":stamp,"entry":days[0],"end":days[-1],"members":len(codes),
             "validLabelReturns":len(values),"omittedMembers":len(codes)-len(values),
             "grossMeanOfValidReturns":observed}
        coverage.append(row)
        print(json.dumps({"pool2014Month":row}),flush=True)
        stamp=days[-1]
    print(json.dumps({"pool2014Benchmark":{"sessions":sum(map(len,months)),"months":len(coverage),
      "observedMonthlyMeanCompounded":wealth-1,"authorNoFeeEqualWeight":.612,
      "portfolioReplicationClaim":False,"label":"equal-weight observed member labels, excludes unresolved dates/shares, no execution guard or fees",
      "coverage":coverage}}),flush=True)
if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
