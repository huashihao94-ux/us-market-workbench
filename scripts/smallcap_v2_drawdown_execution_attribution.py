"""Reconcile actual daily drawdown losses and order blocks, without changing the author strategy."""
import json,sys,os,math
from pathlib import Path
from collections import Counter,defaultdict
import smallcap_v2_full_history_research as h
from smallcap_v2_account import FEE
from smallcap_v2_halt_fixed_roster import inferred_fill_events
from smallcap_v2_jan2014_pilot import partition
from smallcap_v2_2024_minimal_research import shard,positive

START,END="20161125","20181018"

def main(root,yearly):
    old=h.replay_both
    def audit(sessions,plans):
        monthly,full,risk=old(sessions,plans)
        market=shard(root,"market",h.overlaps(h.MARKET,2014,2018))
        execution=shard(root,"execution",h.overlaps(h.EXEC,2014,2018))
        out={}
        for name,rows in (("full",full),("dynamic",risk)):
            base=next(r["nav"] for r in rows if r["date"]==START)
            counters=Counter(); pnl=Counter(); losses=[]; bymonth=defaultdict(Counter); peak=base; min_dd=0
            for i in range(1,len(rows)):
                before,after=rows[i-1],rows[i]; session=sessions[i];day=after["date"]
                assert day==session.date
                if not START<day<=END:continue
                quotes=partition(market,"daily",day); lim=partition(execution,"stk_limit",day)
                markgain=fees=0.; per=Counter()
                for code in set(before["holdings"])|set(after["holdings"]):
                    opening=before["holdings"].get(code,0.)
                    marked=0. if code in session.delistings else opening*session.marks[code].gross_return
                    gain=marked-opening
                    delta=after["holdings"].get(code,0.)-marked
                    fee=abs(delta)*FEE
                    markgain+=gain;fees+=fee;pnl[code]+=(gain-fee)/base
                    m=session.marks.get(code)
                    if abs(delta)>1e-12:
                        counters["fills"]+=1
                        if delta>0:
                            assert m and m.can_buy and m.gross_return<=1.10+1e-10
                        else:assert m and m.can_sell
                        q=quotes.get(code,{})
                        assert positive(q.get("close")) and positive(q.get("vol"))
                        boundary=lim.get(code,{}).get("up_limit" if delta>0 else "down_limit")
                        if not positive(boundary):counters["fillsUsingPriceLimitFallback"]+=1
                        elif delta>0:assert q["close"]<boundary-.0049
                        else:assert q["close"]>boundary+.0049
                    if code in session.delistings and opening>0:counters["heldDelistings"]+=1
                    if opening>0 and m and not m.can_sell:counters["heldNoSellSecurityDays"]+=1
                    if opening>0 and m and not (m.can_sell or m.can_buy):counters["heldBothDirectionsBlockedSecurityDays"]+=1
                assert math.isclose(fees,after["fees"],rel_tol=1e-8,abs_tol=1e-10)
                assert math.isclose(markgain-fees,after["nav"]-before["nav"],rel_tol=1e-8,abs_tol=1e-10)
                counters["sessions"]+=1
                if after["pendingSell"]>1e-8:counters["daysWithPendingSell"]+=1
                if after["pendingBuy"]>1e-8:counters["daysWithPendingBuy"]+=1
                peak=max(peak,after["nav"]);min_dd=min(min_dd,after["nav"]/peak-1)
                bymonth[day[:6]]["markPnlVsOpeningNAV"]+=markgain/base
                bymonth[day[:6]]["feesVsOpeningNAV"]+=fees/base
                losses.append((after["dailyReturn"],day,markgain/base,fees/base))
            end=next(r["nav"] for r in rows if r["date"]==END)
            assert counters["sessions"]==461
            assert math.isclose(sum(pnl.values()),end/base-1,abs_tol=1e-9)
            out[name]={"return":end/base-1,"windowDrawdown":min_dd,"counts":dict(counters),
                       "worstDays":[{"date":d,"dailyReturn":v,"markPnlVsOpeningNAV":g,"feesVsOpeningNAV":f} for v,d,g,f in sorted(losses)[:10]],
                       "topFiveNegativeSecurityContribution":sum(sorted(pnl.values())[:5]),"allNetContribution":sum(pnl.values()),
                       "byMonth":dict(bymonth)}
        Path("drawdown-execution-attribution.json").write_text(json.dumps(out,allow_nan=False))
        print(json.dumps({"drawdownExecutionAttribution":out},allow_nan=False),flush=True)
        return monthly,full,risk
    h.replay_both=audit;os.environ["V2_REPLAY_END_YEAR"]="2018";h.replay(root,yearly)
if __name__=="__main__":main(Path(sys.argv[1]),Path(sys.argv[2]))
