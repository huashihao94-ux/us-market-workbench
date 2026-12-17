"""Reproduce the explicit fixed-weight comparator in guide table 4-1.
Only reuses already computed, encrypted candidate ranks. No rule tuning.
"""
import json, sys
from pathlib import Path
import numpy as np
import smallcap_v2_full_history_research as history
from smallcap_v2_factors import FALLBACK, FIVE

def fixed_weights(ic, signal_month):
    w=FALLBACK.copy()
    assert np.isclose(w.sum(),1)
    return w, {"fallback":False,"finalWeights":dict(zip(FIVE,w*5/6))}

def main():
    mode=sys.argv[1]
    if mode not in ("fixed","dynamic"):raise ValueError("invalid comparison mode")
    if mode=="fixed":history.dynamic_weights=fixed_weights
    original=history.replay_both
    def audited_replay(sessions,plans):
        monthly,full,risk=original(sessions,plans)
        results={}
        for start,end,label in (("20161125","20181018","2016_2018_drawdown"),
                                ("20231031","20231130","2023_november_bse"),
                                ("20231229","20240207","2024_microcap")):
            selected=[p for p in plans if start<p.execution<=end]
            results[label]={"full":history.period_stats(full,start,end),
                            "dynamic":history.period_stats(risk,start,end),
                            "selectedMonths":len(selected),
                            "bseCounts":[{"execution":p.execution,"count":sum(c.endswith(".BJ") for c in p.stocks)} for p in selected],
                            "targets":[{"execution":r["execution"],"target":r["officialTarget"]} for r in monthly if start<r["execution"]<=end]}
        print(json.dumps({"authorWeightAttribution":{"mode":mode,"windows":results,
            "benchmark":{"fixedFullCAGR":.284,"fixedFullMDD":-.431,"fixedDynamicCAGR":.225,"fixedDynamicMDD":-.355,
                         "dynamicFullCAGR":.329,"dynamicFullMDD":-.491,"dynamicRiskCAGR":.261,"dynamicRiskMDD":-.273,
                         "dynamicNovember2023Return":.425,"dynamicNovember2023BSECount":18}}}),flush=True)
        return monthly,full,risk
    history.replay_both=audited_replay
    history.replay(Path(sys.argv[2]),Path(sys.argv[3]))

if __name__=="__main__":main()
