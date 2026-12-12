"""Monthly A-share research watchlist, an explicitly non-V2 observation model."""
import base64
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import numpy as np
import pandas as pd

from tushare_data_center import query, datefmt


def number(value):
    try:
        value = float(value)
    except (ValueError, TypeError):
        return np.nan
    return value if math.isfinite(value) else np.nan


def eligible(code, signal):
    return bool(re.fullmatch(r"(?:60[0135]|68[89])\d{3}\.SH|(?:00[0-3]|30[0-2])\d{3}\.SZ", code)
                or (signal >= "20211115" and re.fullmatch(r"\d{6}\.BJ", code)))


def choose(frame):
    ordered = frame.sort_values(["cap", "code"], na_position="last")
    n = len(ordered)
    pool = ordered.iloc[(n + 50) // 100:n // 2].copy()
    complete = pool.dropna(subset=["cap", "pe", "pb", "ps", "dividend"]).copy()
    complete = complete[(complete[["pe", "pb", "ps"]] > 0).all(axis=1) & (complete.dividend >= 0)]
    if len(complete) < 20:
        raise ValueError("Fewer than 20 complete observation candidates")
    complete["红利"] = complete.dividend.rank(pct=True)
    complete["复合价值"] = (1 / complete[["pe", "pb", "ps"]]).rank(pct=True).mean(axis=1).rank(pct=True)
    complete["低波动"] = (-complete.volatility).rank(pct=True).fillna(.5)
    complete["行业内规模"] = .5
    for _, group in complete[complete.industry.notna()].groupby("industry"):
        if len(group) >= 5:
            complete.loc[group.index, "行业内规模"] = group.cap.rank(ascending=False, pct=True)
    factors = ["红利", "复合价值", "低波动", "行业内规模"]
    weights = np.array([5/18, 5/18, 5/18, 1/6])
    complete["score"] = complete[factors].to_numpy() @ weights
    selected = complete.sort_values(["score", "code"], ascending=[False, True]).head(20)
    output = []
    for rank, row in enumerate(selected.to_dict("records"), 1):
        drivers = sorted(zip(factors, weights), key=lambda item: item[1]*row[item[0]], reverse=True)
        output.append(dict(rank=rank, code=row["code"], name=row["name"], industry=row["industry"],
                           score=row["score"], reasons=[f"{key}分位 {row[key]:.0%}" for key, _ in drivers[:2]],
                           factors={key:row[key] for key in factors}, targetWeight=None))
    audit = dict(listed=n, marketCapMissing=int(ordered.cap.isna().sum()), pool=len(pool),
                 candidates=len(complete), missingInputs={k:int(pool[k].isna().sum()) for k in
                 ["pe", "pb", "ps", "dividend", "volatility", "industry"]})
    return output, audit


def exposure(daily_returns):
    if len(daily_returns) < 60:
        return None, None
    vol = float(np.std(daily_returns[-60:], ddof=1) * np.sqrt(252))
    target = 1.0 if vol == 0 else math.floor(np.clip(.15 / vol, .2, 1) * 10 + .5) / 10
    return target, vol


def publish(months, key):
    payload = dict(strategy="月度小市值观察版", mode="observation", months=months)
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    salt, iv = os.urandom(16), os.urandom(12)
    secret = hashlib.pbkdf2_hmac("sha256", key.encode(), salt, 600000, 32)
    cipher = AESGCM(secret).encrypt(iv, raw, None)
    assert AESGCM(secret).decrypt(iv,cipher,None)==raw
    def b(value):
        return base64.b64encode(value).decode()
    Path("private-smallcap-observer.enc.json").write_text(json.dumps(
        dict(version=1,iterations=600000,salt=b(salt),iv=b(iv),ciphertext=b(cipher))), encoding="utf-8")
    Path("smallcap-observer-status.json").write_text(json.dumps(dict(
        source="Tushare Pro", mode="observation", fullV2Verified=False,
        generatedAt=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        months=[{k:v for k,v in month.items() if k!="stocks"} for month in months]
    ),ensure_ascii=False,indent=2),encoding="utf-8")


def run(dbfile, backtest=False, capture_all=False):
    token, key = os.environ["TUSHARE_TOKEN"], os.environ["WORKBENCH_DATA_KEY"]
    db = sqlite3.connect(dbfile)
    days = [d for d, in db.execute("SELECT d FROM daily ORDER BY d")]
    now = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    today = now.strftime("%Y%m%d")
    start_of_month = today[:6] + "01"
    year_start = today[:4]+"0101"
    calendar_start = str(int(today[:4])-1)+"0701" if backtest else days[-220]
    cal = query(token,"trade_cal",exchange="SSE",start_date=calendar_start,end_date=today,is_open="1")
    sessions = sorted(cal.cal_date.astype(str).unique())
    cutoff = {day[:6]:day for day in sessions if day<start_of_month}
    signals = [day for day in (list(cutoff.values()) if backtest else list(cutoff.values())[-7:]) if day in days]
    if not signals:
        raise RuntimeError("Authenticated cache contains no independently confirmed recent month-end")
    profiles = {}
    for status in ("L","D","P"):
        stocks = query(token,"stock_basic",list_status=status,fields="ts_code,name,list_date,delist_date")
        profiles.update({str(r["ts_code"]):r for r in stocks.to_dict("records")})
    metadata = Path("private-pdf-metadata.enc.json")
    intervals = defaultdict(set)
    if metadata.exists():
        envelope = json.loads(metadata.read_text(encoding="utf-8"))
        b = base64.b64decode
        secret = hashlib.pbkdf2_hmac("sha256",key.encode(),b(envelope["salt"]),envelope["iterations"],32)
        meta = json.loads(AESGCM(secret).decrypt(b(envelope["iv"]),b(envelope["ciphertext"]),None))
        for group in meta.get("industryIntervals",{}).values():
            for r in group:
                if r.get("ts_code") and r.get("in_date") and r.get("l1_name"):
                    intervals[r["ts_code"]].add((str(r["in_date"]),str(r.get("out_date") or "99999999"),r["l1_name"]))
    first_day=days[max(0,days.index(signals[0])-253)]
    panel = {}
    cap = {}
    as_of_caps = {}
    for day,raw in db.execute("SELECT d,rows FROM daily WHERE d>=? ORDER BY d",(first_day,)):
        rec = json.loads(raw)
        panel[day] = {r["ts_code"]:number(r.get("adj_close")) for r in rec}
        for r in rec:
            value=number(r.get("mcap"))
            if value>0:
                cap[r["ts_code"]]=value
        if day in signals:
            as_of_caps[day]=cap.copy()
    db.close()
    adj = pd.DataFrame.from_dict(panel,orient="index").sort_index()
    returns = adj.ffill().pct_change(fill_method=None).where(adj.notna())
    months = []
    gaps = [
        "观察版：使用供应商滚动股息率与倒数估值。严格口径的实施分红、财报版本及盈利剔除尚未复核。",
        "质量增长、六个月残差动量和动态 IC 权重尚未复现。观察版采用三项等分加行业内规模。",
        "缺失低波或行业时使用中性分，低波依据现有认证历史库。北交所低波覆盖受限。",
        "仓位估算使用连续、月度换仓的观察名单，按复权收盘、停牌估值不变及单边 0.10% 费用计算。逐笔订单、涨跌停与退市核销未完成复核，正式 V2 仓位留空。"
    ]
    for signal in signals:
        fields="ts_code,trade_date,total_mv,pe_ttm,pb,ps_ttm,dv_ttm"
        basic=query(token,"daily_basic",trade_date=signal,fields=fields)
        if not 2000<=len(basic)<6000 or basic.ts_code.duplicated().any() or set(basic.trade_date.astype(str))!={signal}:
            raise RuntimeError("Invalid month-end valuation cross section")
        screen = basic.set_index("ts_code").to_dict("index")
        horizon = returns.loc[:signal].tail(252)
        vol = (horizon.std(ddof=1)*np.sqrt(252)).where((horizon.count()>=202)&(horizon.tail(5).count()>0))
        records=[]
        for code,info in profiles.items():
            listed=str(info.get("list_date") or "")
            end=str(info.get("delist_date") or "")
            if not eligible(code,signal) or not re.fullmatch(r"[0-9]{8}",listed) or listed>signal or (re.fullmatch(r"[0-9]{8}",end) and end<=signal):
                continue
            daily=screen.get(code,{})
            labels={label for start,end,label in intervals[code] if start<=signal<end}
            mc=number(daily.get("total_mv"))
            records.append(dict(code=code,name=str(info.get("name") or code),cap=mc*10000 if mc>0 else as_of_caps[signal].get(code,np.nan),
                                pe=number(daily.get("pe_ttm")),pb=number(daily.get("pb")),ps=number(daily.get("ps_ttm")),
                                dividend=number(daily.get("dv_ttm")),volatility=number(vol.get(code)),
                                industry=next(iter(labels)) if len(labels)==1 else None))
        selected,audit=choose(pd.DataFrame(records))
        following=next((d for d in sessions if d>signal),None)
        months.append(dict(signal=datefmt(signal),execution=datefmt(following) if following else None,
                           stocks=selected,audit=audit,gaps=gaps,officialTarget=None))
    # Beijing stocks are outside the main SQLite board filter. Query only the
    # selected names directly, overlapping the portfolio observation window.
    missing_codes={r["code"] for m in months for r in m["stocks"] if r["code"] not in adj}
    for code in sorted(missing_codes):
        prices=query(token,"daily",ts_code=code,start_date=signals[0],end_date=days[-1],fields="ts_code,trade_date,close")
        factors=query(token,"adj_factor",ts_code=code,start_date=signals[0],end_date=days[-1],fields="ts_code,trade_date,adj_factor")
        if prices.empty or factors.empty:
            continue
        matched=prices.merge(factors,on=["ts_code","trade_date"],validate="one_to_one")
        series=(matched.close*matched.adj_factor).where((matched.close>0)&(matched.adj_factor>0))
        adj[code]=pd.Series(series.to_numpy(),index=matched.trade_date.astype(str)).reindex(adj.index)
    # Paper account: rebalance after the first session's return, trade only
    # when every target and outgoing holding has an observed close.
    daily_returns=[]
    holdings={}
    cash=1.
    last_nav=1.
    monthly_signal={m["signal"].replace("-",""):m for m in months}
    executions={m["execution"].replace("-",""):[r["code"] for r in m["stocks"]] for m in months if m["execution"]}
    price_returns=adj.ffill().pct_change(fill_method=None)
    order=None
    started=False
    for day in days[days.index(signals[0]):]:
        for code in holdings:
            ret=number(price_returns.at[day,code])
            if np.isfinite(ret):
                holdings[code]*=1+ret
        if day in executions:
            order=executions[day]
        if order and all(code in adj and np.isfinite(adj.at[day,code]) for code in set(order)|holdings.keys()):
            nav=cash+sum(holdings.values())
            per_stock=nav/20
            costs=.001*sum(abs((per_stock if code in order else 0)-holdings.get(code,0)) for code in set(order)|holdings.keys())
            holdings={code:(nav-costs)/20 for code in order}
            cash=0.
            order=None
            started=True
        nav=cash+sum(holdings.values())
        if started:
            daily_returns.append(nav/last_nav-1)
        last_nav=nav
        if day in monthly_signal:
            m=monthly_signal[day]
            target,vol=exposure(daily_returns)
            m.update(observationTarget=target,annualizedVolatility=vol,accountDays=len(daily_returns))
            if target is not None:
                for stock in m["stocks"]:
                    stock["targetWeight"]=target/20
    if backtest:
        report_backtest(months,adj,price_returns,year_start)
        return
    if capture_all:
        return months
    publish(months[-4:],key)
    print("OBSERVATION_MONTHS",[(m["signal"],len(m["stocks"]),m["observationTarget"]) for m in months],flush=True)


def report_backtest(months, adj, returns, year_start):
    executions = {
        m["execution"].replace("-", ""):m for m in months if m["execution"] and m["execution"].replace("-", "")>=year_start
    }
    days = [day for day in adj.index if day>=year_start]
    if not days or days[0] not in executions:
        raise ValueError("The previous December signal or first trading session is missing")
    cash = nav = 1.
    holdings = {}
    pending = None
    peak = 1.
    peak_gain = 1.
    high_date = None
    low_drawdown = 0.
    drawdown_date = None
    entries = []
    for day in days:
        for code in holdings:
            move = number(returns.at[day,code])
            if np.isfinite(move):
                holdings[code] *= 1+move
        if day in executions:
            month = executions[day]
            target = month["observationTarget"]
            if target is None:
                raise ValueError("The observation account needs 60 warm-up returns before the test year")
            pending = (target, [stock["code"] for stock in month["stocks"]])
        if pending:
            target, codes = pending
            union = sorted(holdings.keys() | set(codes))
            if all(code in adj and np.isfinite(adj.at[day,code]) for code in union):
                value = cash+sum(holdings.values())
                after_fees = value
                for _ in range(5):
                    turnover = sum(abs(after_fees*target/20*(code in codes)-holdings.get(code,0.)) for code in union)
                    after_fees = value-.001*turnover
                holdings = {code:after_fees*target/20 for code in codes}
                cash = after_fees*(1-target)
                pending = None
        nav = cash+sum(holdings.values())
        if nav > peak_gain:
            peak_gain, high_date = nav, day
        peak = max(peak,nav)
        drawdown = nav/peak-1
        if drawdown < low_drawdown:
            low_drawdown,drawdown_date = drawdown,day
        entries.append(dict(date=datefmt(day),nav=nav,drawdown=drawdown,stockWeight=sum(holdings.values())/nav))
    result = dict(
        source="Tushare Pro", mode="observation", fullV2Verified=False,
        start=datefmt(days[0]), end=datefmt(days[-1]), sessions=len(days),
        returnYtd=nav-1, peakReturn=peak_gain-1, peakDate=datefmt(high_date) if high_date else None,
        maxDrawdown=low_drawdown, drawdownDate=datefmt(drawdown_date) if drawdown_date else None,
        targets=[dict(signal=m["signal"],execution=m["execution"],target=m["observationTarget"]) for day,m in executions.items() if day<=days[-1]],
        daily=entries)
    Path("smallcap-observer-ytd.json").write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2),encoding="utf-8")
    print("YTD",json.dumps({k:v for k,v in result.items() if k!="daily"},ensure_ascii=False),flush=True)


if __name__=="__main__":
    run(sys.argv[1], "--year-to-date" in sys.argv[2:])
