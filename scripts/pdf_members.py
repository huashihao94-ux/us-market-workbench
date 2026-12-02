"""PDF v1.0.1 constituent proxy rules; no future membership backfill.
Reference: A-share five-market reproduction guide, pp. 16-18, 26-28.
Monthly vendor weights are evidence only, never effective dates.
"""
import math
import pandas as pd

SPECS={
 "chinext100":dict(n=100,prefixes=("300","301","302"),months=(6,12),lookback=6,age=6,lower=70,upper=130),
 "star50":dict(n=50,prefixes=("688","689"),months=(3,6,9,12),lookback=12,age=12,lower=40,upper=60),
}

def effective_day(year,month,calendar):
    first=pd.Timestamp(year=year,month=month,day=1)
    friday=first+pd.Timedelta(days=(4-first.weekday())%7+7)
    following=calendar[(calendar>friday)&(calendar<=friday+pd.Timedelta(days=14))]
    return following.min() if len(following) else None

def choose_members(ranked,previous,n,lower,upper):
    ranked=list(dict.fromkeys(ranked))
    if len(ranked)<n:raise ValueError("Insufficient eligible candidates")
    if not previous:return ranked[:n]
    old=set(previous)&set(ranked)
    strong_new=[c for c in ranked[:lower] if c not in old]
    buffered_old=[c for c in ranked[:upper] if c in old]
    priority=list(dict.fromkeys(strong_new+buffered_old+ranked))[:n]
    new_limit=max(n//10,n-len(old))
    chosen_new=[c for c in priority if c not in old][:new_limit]
    chosen_old=[c for c in priority if c in old]
    chosen_old += [c for c in ranked if c in old and c not in chosen_old]
    selected=chosen_new+chosen_old[:n-len(chosen_new)]
    if len(selected)<n:selected += [c for c in ranked if c not in selected][:n-len(selected)]
    return sorted(selected,key=ranked.index)

def simulate_memberships(panel,key,calendar):
    """panel: date, code (TS suffix allowed), listed, st, cap (CNY), amount (CNY)."""
    spec=SPECS[key]
    calendar=pd.DatetimeIndex(calendar)
    board=panel[panel.code.str.startswith(spec["prefixes"])]
    snapshots,previous=[],set()
    for year in range(2020,calendar[-1].year+1):
        for month in spec["months"]:
            if (year,month)<(2020,12):continue
            effective=effective_day(year,month,calendar)
            if effective is None:continue
            cutoff=pd.Timestamp(year=year,month=month,day=1)-pd.offsets.MonthEnd(2)
            start=cutoff-pd.DateOffset(months=spec["lookback"])
            history=board[(board.date>start)&(board.date<=cutoff)]
            if calendar[0]>start or history.empty:continue
            cross=history[history.date==history.date.max()].set_index("code")
            age=spec["age"]
            if key=="star50" and (cross.listed<cutoff-pd.DateOffset(months=12)).sum()<100:age=6
            eligible=cross[(~cross.st)&(cross.listed<cutoff-pd.DateOffset(months=age))&cross.cap.gt(0)]
            avg=history.assign(cap=history.cap.where(history.cap.gt(0)),amount=history.amount.where(history.amount.ge(0))).groupby("code")[["cap","amount"]].mean()
            eligible=avg.reindex(eligible.index).dropna().sort_index().sort_values(["amount","cap"],ascending=[False,False],kind="stable")
            eligible=eligible.head(len(eligible)-math.floor(len(eligible)*.1))
            ranked=eligible.reset_index().sort_values(["cap","code"],ascending=[False,True]).code.tolist()
            if len(ranked)<spec["n"]:
                if effective>=pd.Timestamp("2022-01-01"):raise ValueError(f"{key}: insufficient candidates at {cutoff.date()}")
                continue
            chosen=choose_members(ranked,previous,spec["n"],spec["lower"],spec["upper"])
            if len(chosen)!=spec["n"] or len(set(chosen))!=spec["n"]:raise ValueError("Invalid simulated membership")
            snapshots.append(dict(date=effective.strftime("%Y%m%d"),cutoff=cutoff.strftime("%Y%m%d"),source="simulated",codes=chosen,age_months=age,added=sorted(set(chosen)-previous),removed=sorted(previous-set(chosen))))
            previous=set(chosen)
    return snapshots

def self_test():
    cal=pd.to_datetime(["2024-06-14","2024-06-18"])
    assert effective_day(2024,6,cal)==pd.Timestamp("2024-06-18")
    prev=list(range(100));ranked=list(range(100,140))+prev
    selected=choose_members(ranked,prev,100,70,130)
    assert len(set(selected))==100 and len(set(selected)-set(prev))==10
    assert (pd.Timestamp("2026-06-01")-pd.offsets.MonthEnd(2)).strftime("%Y%m%d")=="20260430"
    print("PDF membership rule tests passed: holiday, buffer, review cutoff")
if __name__=="__main__":self_test()
