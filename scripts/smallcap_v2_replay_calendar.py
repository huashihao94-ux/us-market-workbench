"""Fetch one official SSE calendar for all replay years; fail closed."""
import os,json
from pathlib import Path
from tushare_data_center import query
from smallcap_v2_full_history_research import window
lo=window(2013)[0];hi=window(2026)[1]
official=query(os.environ["TUSHARE_TOKEN"],"trade_cal",exchange="SSE",start_date=lo,end_date=hi,is_open="1",fields="cal_date,is_open")
dates=sorted(official.cal_date.astype(str).tolist())
if not dates or len(dates)!=len(set(dates)) or len(dates)>=6000 or not (official.is_open.astype(str)=="1").all() or dates[0]<lo or dates[-1]>hi:
    raise ValueError("invalid official calendar")
Path("official-calendar.json").write_text(json.dumps({"exchange":"SSE","start":lo,"end":hi,"dates":dates}))
print("Official SSE trade dates:",len(dates),lo,hi)
