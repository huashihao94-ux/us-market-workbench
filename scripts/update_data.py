#!/usr/bin/env python3
"""Fetch S&P 500 (^GSPC) and Nasdaq Composite (^IXIC) history, calculate market phase.
All metrics are calculated from daily CLOSE, not intraday quotes. No fictional fallbacks.
"""
import csv
import io
import json
import os
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from math import log, sqrt
from statistics import median, stdev
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo
import requests

from us_decisions import nasdaq_decisions
from index_snapshot import completed_session_window, complete_index, trusted_prior_index, monthly_session_window
from us_momentum import equity_momentum, reinvested_closes, merge_monthly_momentum
from us_risk_monitor import monitor
from shiller_cape import cape_data

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36", "Accept": "text/csv,application/json,*/*"}
SPECS = {
    "sp500": {"name": "标普500", "ticker": "^GSPC", "stooq": "^spx", "bottoms": ["2010-07-02", "2015-08-25", "2018-12-24", "2020-03-23", "2025-04-08", "2026-03-30"]},
    "nasdaq": {"name": "纳斯达克综合指数", "ticker": "^IXIC", "stooq": "^ndq", "bottoms": ["2010-07-02", "2012-11-15", "2015-08-25", "2018-12-24", "2020-03-23", "2025-04-08", "2026-03-30"]}
}

def yahoo(symbol, *, adjusted=False):
    errors = []
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            url = "https://" + host + "/v8/finance/chart/" + quote(symbol, safe="")
            headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"} if adjusted else UA
            res = requests.get(url, params={"range": "1y" if adjusted else "max", "interval": "1d"},
                               headers=headers, timeout=28)
            res.raise_for_status()
            payload = res.json()["chart"]
            if payload.get("error"):
                raise ValueError(str(payload["error"]))
            data = payload["result"][0]
            quotes = (data["indicators"]["adjclose"][0]["adjclose"] if adjusted
                      else data["indicators"]["quote"][0]["close"])
            regular = data["meta"]["currentTradingPeriod"]["regular"]
            incomplete = datetime.now(timezone.utc).timestamp() < regular["end"]
            partial_date = datetime.fromtimestamp(regular["start"], ZoneInfo("America/New_York")).date()
            rows = {}
            for ts, close in zip(data["timestamp"], quotes):
                if close is not None and close > 0:
                    date = datetime.fromtimestamp(ts, ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
                    if adjusted and incomplete and date == partial_date.isoformat():
                        continue
                    if date >= "1999-01-01":
                        rows[date] = round(float(close), 4)
            if len(rows) < (100 if adjusted else 2000):
                raise ValueError("Not enough data for historical comparisons")
            return sorted(rows.items()), "Yahoo Finance（复权收盘价）" if adjusted else "Yahoo Finance（日收盘价）"
        except Exception as exc:
            errors.append(str(exc)[:180])
            time.sleep(1)
    raise RuntimeError("Yahoo: " + " / ".join(errors))

def stooq(symbol):
    url = "https://stooq.com/q/d/l/"
    resp = requests.get(url, params={"s": symbol, "i": "d", "d1": "19990101"}, headers=UA, timeout=35)
    resp.raise_for_status()
    parsed = list(csv.DictReader(io.StringIO(resp.text)))
    rows = {}
    for p in parsed:
        try:
            dt = p["Date"]
            close = float(p["Close"])
            if close > 0 and dt >= "1999-01-01":
                rows[dt] = round(close, 4)
        except (KeyError, ValueError, TypeError):
            pass
    if len(rows) < 2000:
        raise ValueError("Stooq response invalid or historical data incomplete")
    return sorted(rows.items()), "Stooq（日收盘价）"

def fred(spec):
    """
    FRED graph CSV needs no API key. S&P 500 data on FRED is limited
    to its latest 10 years, so earlier S&P historical curves may be missing.
    """
    series_id = "SP500" if spec["ticker"] == "^GSPC" else "NASDAQCOM"
    response = requests.get(
        "https://fred.stlouisfed.org/graph/fredgraph.csv",
        params={"id": series_id},
        timeout=35,
    )
    response.raise_for_status()
    lines = list(csv.reader(io.StringIO(response.text.lstrip("\ufeff"))))
    if not lines or series_id not in lines[0]:
        raise ValueError("Unexpected FRED response, CSV header missing series name")
    price_col = lines[0].index(series_id)
    rows = {}
    for fields in lines[1:]:
        if len(fields) <= price_col:
            continue
        date, value = fields[0].strip(), fields[price_col].strip()
        if value in {"", "."}:
            continue
        try:
            price = float(value)
            if price > 0:
                rows[date] = round(price, 4)
        except ValueError:
            continue
    if len(rows) < 250:
        raise ValueError("FRED did not return enough daily closing observations")
    if series_id == "NASDAQCOM" and min(rows) > "1998-01-01":
        raise ValueError("Nasdaq history lacks warm-up for early crisis periods")
    return sorted(rows.items()), "FRED（美联储经济数据库，日收盘数据）"



def cboe_sp500(spec):
    if spec["ticker"] != "^GSPC":
        raise ValueError("Cboe SPX file is only for S&P 500")
    url = "https://cdn.cboe.com/api/global/us_indices/daily_prices/SPX_History.csv"
    response = requests.get(url, headers=UA, timeout=25)
    response.raise_for_status()
    rows = {}
    reader = csv.DictReader(io.StringIO(response.text.lstrip("\ufeff")))
    for line in reader:
        try:
            raw_date = (line.get("DATE") or line.get("Date") or "").strip()
            raw_value = (line.get("SPX") or "").replace(",", "").strip()
            date = datetime.strptime(raw_date, "%m/%d/%Y").strftime("%Y-%m-%d")
            value = float(raw_value)
            if date >= "1999-01-01" and value > 0:
                rows[date] = round(value, 4)
        except (ValueError, TypeError):
            continue
    if len(rows) < 2000:
        raise ValueError(f"Cboe SPX returned only {len(rows)} valid observations")
    return sorted(rows.items()), "Cboe SPX Historical Daily Prices"


def nasdaq_index_history(spec):
    if spec["ticker"] != "^IXIC":
        raise ValueError("Nasdaq provider only supports Composite")
    # Nasdaq's public historical endpoint; may restrict cloud access or date windows.
    url = "https://api.nasdaq.com/api/quote/COMP/historical"
    headers = {**UA, "Accept": "application/json", "Origin": "https://www.nasdaq.com",
               "Referer": "https://www.nasdaq.com/", "Accept-Language": "en-US,en;q=0.9"}
    ranges = (("2009-01-01", "2015-12-31"),
              ("2016-01-01", "2022-12-31"),
              ("2023-01-01", datetime.now(timezone.utc).date().isoformat()))
    parsed = {}
    for start, end in ranges:
        res = requests.get(url,
                           params={"assetclass":"index","fromdate":start,"todate":end,
                                   "limit":5000, "offset":0},
                           headers=headers, timeout=22)
        res.raise_for_status()
        j = res.json()
        block = j.get("data") or {}
        table = block.get("tradesTable") or {}
        items = table.get("rows") or []
        for item in items:
            try:
                ds = str(item.get("date","")).strip()
                date = datetime.strptime(ds, "%m/%d/%Y").strftime("%Y-%m-%d") if "/" in ds else ds[:10]
                raw = str(item.get("close") or item.get("close/last") or "").replace("$","").replace(",","").strip()
                p = float(raw)
                if p > 0 and date >= "1999-01-01":
                    parsed[date] = round(p,4)
            except (ValueError, TypeError):
                continue
        print(f"Nasdaq public history {start}-{end}: {len(items)} source rows",flush=True)
        if len(items) == 0:
            raise ValueError("Nasdaq historical endpoint returned no rows")
    if len(parsed) < 300:
        raise ValueError(f"Nasdaq historical endpoint returned only {len(parsed)} valid observations")
    return sorted(parsed.items()), "Nasdaq public historical API (Composite)"


def yahoo_recent(spec, expected_session):
    """Fill lagging official index-history feeds with latest completed US sessions.
    Yahoo chart is unofficial and may 429; read-only public proxy fallback.
    Never treat intraday price as a completed daily close.
    """
    from urllib.parse import quote as pct_encode
    from datetime import timedelta
    ticker=pct_encode(spec["ticker"],safe="")
    url=f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=3mo&interval=1d"
    sources=[(url,"Yahoo Finance latest daily closes"),
             ("https://proxy.cors.dev/"+url,"Yahoo Finance daily closes via public proxy")]
    completed=datetime.fromisoformat(expected_session).date()
    for uri,source in sources:
        try:
            response=requests.get(uri,headers=UA,timeout=26)
            response.raise_for_status()
            result=response.json()["chart"]["result"][0]
            quotes=result["indicators"]["quote"][0]["close"]
            values={}
            for ts,price in zip(result["timestamp"],quotes):
                if price is None or price<=0:continue
                date=datetime.fromtimestamp(ts,ZoneInfo("America/New_York")).date()
                if date<=completed:
                    values[date.isoformat()]=round(float(price),4)
            if len(values)<10:
                raise ValueError("Latest data returned too few closed daily sessions")
            return values,source
        except Exception as error:
            print("Yahoo recent fallback:",str(error)[:110],file=sys.stderr,flush=True)
    return {},None

def fetch(spec, expected_session):
    if spec["ticker"] == "^GSPC":
        providers = [
            ("Cboe", lambda: cboe_sp500(spec)),
            ("FRED", lambda: fred(spec)),
            ("Yahoo Finance", lambda: yahoo(spec["ticker"])),
            ("Stooq", lambda: stooq(spec["stooq"])),
        ]
    else:
        providers = [
            ("FRED", lambda: fred(spec)),
            ("Nasdaq history", lambda: nasdaq_index_history(spec)),
            ("Yahoo Finance", lambda: yahoo(spec["ticker"])),
            ("Stooq", lambda: stooq(spec["stooq"])),
        ]
    errors = []
    for name, supplier in providers:
        try:
            print(f"Trying {name} for {spec['ticker']}", flush=True)
            rows, source = supplier()
            # Never consume an unfinished session, even if a feed has already emitted a row.
            rows = [(d, v) for d, v in rows if d <= expected_session]
            if len(rows) < 300:
                raise ValueError(f"Only {len(rows)} daily rows")
            latest = datetime.fromisoformat(rows[-1][0]).date()
            age_days = (datetime.now(timezone.utc).date() - latest).days
            if age_days > 14:
                raise ValueError(f"Latest observation {latest} is {age_days} days old")
            latest_quotes, recent_source=yahoo_recent(spec, expected_session)
            if latest_quotes:
                old_date=rows[-1][0]
                merged=dict(rows)
                for date,value in latest_quotes.items():
                    # Yahoo is only used to append days missing in archival data.
                    if date>old_date:
                        previous=merged[max(merged)]
                        if abs(value/previous-1)>0.15:
                            raise ValueError("Newest index quote differs >15%; refuse unsafe merge")
                        merged[date]=value
                if max(merged)>old_date:
                    rows=sorted(merged.items())
                    source=source+" + "+recent_source
            if rows[-1][0] != expected_session:
                raise ValueError(f"Missing completed session {expected_session}; latest {rows[-1][0]}")
            print(f"{name}: {len(rows)} days; latest {rows[-1][0]}", flush=True)
            return rows, source
        except Exception as error:
            message = f"{name}: {type(error).__name__}: {str(error)[:250]}"
            print(message, file=sys.stderr, flush=True)
            errors.append(message)
    raise RuntimeError("All providers failed: " + " | ".join(errors))

def match_drawdown_history(dates, closes):
    """Match the first comparable observation per rolling-high episode."""
    if len(closes) < 252:
        return None
    peaks = deque()
    returns = [log(b / a) for a, b in zip(closes, closes[1:])]
    observations = []
    for i, price in enumerate(closes):
        while peaks and peaks[0] <= i - 252:
            peaks.popleft()
        while peaks and closes[peaks[-1]] < price:
            peaks.pop()
        peaks.append(i)
        if i >= 251:
            peak = peaks[0]
            observations.append((i, peak, price / closes[peak] - 1,
                                 stdev(returns[i - 21:i]) * sqrt(252)))
    current, high, drawdown, volatility = observations[-1]
    samples = []
    seen = set()
    for i, peak, dd, vol in observations:
        if i + 60 >= high or peak in seen:
            continue
        if dd >= 0 or abs(dd - drawdown) > 0.025 or abs((i - peak) - (current - high)) > 5:
            continue
        if abs(vol - volatility) > 0.05:
            continue
        seen.add(peak)
        samples.append({
            "asof": dates[i],
            "newLow": min(closes[i + 1:i + 61]) < min(closes[peak:i + 1]),
            "return60": closes[i + 60] / closes[i] - 1,
        })
    return {
        "asof": dates[current], "coverageStart": dates[251], "count": len(samples),
        "newLows": sum(x["newLow"] for x in samples),
        "medianReturn": median(x["return60"] for x in samples) if samples else None,
        "recent": samples[-5:],
    }


def make_index(spec, rows, source):
    dates = [d for d, c in rows]
    closes = [c for d, c in rows]
    n = len(closes)
    if n < 300:
        raise ValueError("Insufficient history")
    # Historical sample lows are reproduced from the video, not recomputed.
    # Plot lines and latest metrics use a consistent daily-close methodology.
    ma200, rolling_high, drawdown, deviation = [], [], [], []
    total = 0.0
    for i, p in enumerate(closes):
        total += p
        if i >= 200:
            total -= closes[i-200]
        sma = total / 200 if i >= 199 else None
        high = max(closes[max(0, i-251):i+1])
        ma200.append(sma)
        rolling_high.append(high)
        drawdown.append(round((p / high - 1) * 100, 3))
        deviation.append(round((p / sma - 1) * 100, 3) if sma else None)

    # Current market episode begins at the maximum close over the latest 252 trading sessions.
    recent_start = max(0, n-252)
    peak_idx = max(range(recent_start, n), key=lambda i: closes[i])
    def path(start, end):
        return [{"d": dates[i], "x": i-start, "dd": drawdown[i], "ma": deviation[i]}
                for i in range(start, min(end+1, n)) if deviation[i] is not None]

    # For backtest comparisons, anchor each episode at its preceding 1-year closing high.
    # Use historical per-episode peak for drawdown (not rolling high which can change later).
    episodes = []
    for date in spec["bottoms"]:
        idx = min(range(n), key=lambda i: abs((datetime.fromisoformat(dates[i]) - datetime.fromisoformat(date)).days))
        if abs((datetime.fromisoformat(dates[idx]) - datetime.fromisoformat(date)).days) > 6:
            continue
        before = max(0, idx-251)
        peak = max(range(before, idx+1), key=lambda i: closes[i])
        line = []
        for i in range(peak, min(n, idx+121)):
            if deviation[i] is not None:
                line.append({"x": i-peak, "d": dates[i],
                             "dd": round((closes[i]/closes[peak]-1)*100, 3),
                             "ma": deviation[i]})
        episodes.append({"date": date, "lowDate": dates[idx], "peakDate": dates[peak],
                         "bottomX": idx-peak, "points": line})

    return {
        "historicalMatches": match_drawdown_history(dates, closes),
        "decisions": nasdaq_decisions(rows, ma200) if spec["ticker"] == "^IXIC" else None,
        "name": spec["name"], "ticker": spec["ticker"], "source": source,
        "asof": dates[-1], "price": round(closes[-1], 2),
        "ma200": round(ma200[-1], 2),
        "high1y": round(closes[peak_idx], 2),
        "highDate": dates[peak_idx], "daysFromHigh": n-1-peak_idx,
        "drawdown": round((closes[-1] / closes[peak_idx]-1)*100, 3),
        "deviation": deviation[-1],
        "current": [{"x":i-peak_idx, "d":dates[i],
                     "dd":round((closes[i]/closes[peak_idx]-1)*100, 3),
                     "ma": deviation[i]}
                    for i in range(peak_idx, n) if deviation[i] is not None],
        "episodes": episodes,
        "recent": [{"d": dates[i], "v": round(closes[i],2)} for i in range(max(0,n-260),n)]
    }

def exchange_etf_history(ticker, asof):
    """Recover recent total returns from exchange closes and cash distributions."""
    headers = {**UA, "Accept": "application/json", "Origin": "https://www.nasdaq.com",
               "Referer": "https://www.nasdaq.com/"}
    route = f"https://api.nasdaq.com/api/quote/{ticker}"
    recent = (date.fromisoformat(asof) - timedelta(days=420)).isoformat()
    response = requests.get(route + "/historical", params={
        "assetclass": "etf", "fromdate": recent, "todate": asof, "limit": 500,
    }, headers=headers, timeout=20)
    response.raise_for_status()
    payload = response.json()["data"]
    entries = payload["tradesTable"]["rows"]
    if len(entries) != int(payload["totalRecords"]) or len(entries) < 100:
        raise ValueError("ETF history incomplete")
    rows = sorted((datetime.strptime(row["date"], "%m/%d/%Y").date().isoformat(),
                   float(row["close"].replace("$", "").replace(",", ""))) for row in entries)
    dividends = {}
    if ticker == "SPY":
        from openpyxl import load_workbook
        data = requests.get(
            "https://www.ssga.com/library-content/products/fund-data/etfs/us/"
            "spdr-etf-historical-distributions.xlsx", headers=UA, timeout=30,
        )
        data.raise_for_status()
        workbook = load_workbook(io.BytesIO(data.content), read_only=True, data_only=True)
        try:
            for row in workbook["dividend"].iter_rows(min_row=2, values_only=True):
                if row[1] == ticker:
                    ex = row[3]
                    day = ex.date().isoformat() if isinstance(ex, datetime) else (
                        ex.isoformat() if isinstance(ex, date)
                        else datetime.strptime(ex, "%m/%d/%Y").date().isoformat()
                    )
                    for amount in row[6:9]:
                        if amount not in (None, "", "-", "—", "N/A"):
                            dividends[day] = dividends.get(day, 0) + float(amount)
        finally:
            workbook.close()
        source = "Nasdaq 收盘价 / State Street 分配记录"
    elif ticker in {"GLD", "SLV"}:
        return list(reinvested_closes(rows, {}).items()), "Nasdaq 收盘价（基金发行方披露无定期分配）"
    else:
        data = requests.get(route + "/dividends", params={"assetclass": "etf"},
                            headers=headers, timeout=20)
        data.raise_for_status()
        for row in data.json()["data"]["dividends"]["rows"]:
            day = datetime.strptime(row["exOrEffDate"], "%m/%d/%Y").date().isoformat()
            dividends[day] = dividends.get(day, 0) + float(row["amount"].replace("$", ""))
        source = "Nasdaq 收盘价及现金股息"
    settled_dividends = {d: value for d, value in dividends.items() if rows[0][0] <= d <= asof}
    coverage = [rows[0][0], *sorted(settled_dividends), asof]
    quarter_gap = any(
        (date.fromisoformat(b) - date.fromisoformat(a)).days > 110 for a, b in zip(coverage, coverage[1:])
    )
    if (not dividends or (ticker in {"SPY", "QQQ"} and (not settled_dividends or quarter_gap))
            or set(settled_dividends) - dict(rows).keys()):
        raise ValueError("ETF distribution history incomplete")
    return list(reinvested_closes(rows, settled_dividends).items()), source + "（股息再投资）"


MOMENTUM_TICKERS = (
    "SPY", "QQQ", "IWM", "EFA", "EEM", "EWJ", "SHY", "IEF", "TLT",
    "GLD", "SLV", "DBC", "USO", "FXE", "FXY", "FXB", "FXA",
)


def collect_equity_momentum(asof):
    import exchange_calendars

    calendar = exchange_calendars.get_calendar("XNYS", start="1998-01-01")
    days = calendar.sessions_in_range(calendar.first_session, calendar.session_offset(
        calendar.date_to_session(asof), 5
    ))
    sessions = [d.date().isoformat() for d in days]
    month_ends = {a for a, b in zip(sessions, sessions[1:]) if a[:7] != b[:7]}
    rate_url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3"
    for attempt in range(2):
        try:
            response = requests.get(rate_url, timeout=18)
            response.raise_for_status()
            break
        except requests.RequestException:
            if attempt == 1:
                raise
    rates = {row.get("observation_date") or row["DATE"]: float(row["DTB3"])
             for row in csv.DictReader(io.StringIO(response.text))
             if row.get("DTB3") not in (None, "", ".")}
    output = {"asof": asof, "cashAsOf": max(rates), "assets": {}, "errors": {}}
    def collect(ticker):
        try:
            rows, source = exchange_etf_history(ticker, asof)
        except Exception as primary:
            try:
                rows, source = yahoo(ticker, adjusted=True)
            except Exception as fallback:
                raise RuntimeError(f"Exchange: {primary}; Yahoo: {fallback}") from fallback
        return {
            **equity_momentum(dict(rows), rates, sessions, month_ends, asof),
            "source": source, "asof": rows[-1][0],
        }

    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = {ticker: pool.submit(collect, ticker) for ticker in MOMENTUM_TICKERS}
        for ticker, task in tasks.items():
            try:
                output["assets"][ticker] = task.result()
            except Exception as exc:
                output["errors"][ticker] = str(exc)[:180]
    return output


def main():
    now = datetime.now(timezone.utc)
    expected, valid_through = completed_session_window(now)
    result = {"updatedAt": now.isoformat(), "expectedSession": expected,
              "validThrough": valid_through, "indices": {}, "errors": [], "refreshWarnings": []}
    prior = None
    if OUT.exists():
        try: prior = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception: pass
    histories = {}
    for key, spec in SPECS.items():
        try:
            rows, source = fetch(spec, expected)
            snapshot = make_index(spec, rows, source)
            if not complete_index(snapshot, key, expected):
                raise ValueError("Index snapshot failed completed-session validation")
            histories[key] = rows
            result["indices"][key] = {**snapshot, "validatedSession": expected,
                                       "validatedAt": datetime.now(timezone.utc).isoformat(),
                                       "stale": False, "refreshState": "fresh"}
            print(key, len(rows), rows[-1][0], source, flush=True)
        except Exception as exc:
            print(key, "FAILED", str(exc), file=sys.stderr)
            message = key + ": " + str(exc)[:500]
            retained = trusted_prior_index(prior, key, expected)
            if retained is not None:
                result["indices"][key] = retained
                result["refreshWarnings"].append(message)
            else:
                result["errors"].append(message)
                old = (prior or {}).get("indices", {}).get(key)
                if old:
                    result["indices"][key] = {**old, "stale": True,
                                               "refreshState": "stale"}
    # Monthly ETF positions do not depend on daily equity index downloads.
    formal, effective, expiration = monthly_session_window(expected)
    previous_momentum = (prior or {}).get("equityMomentum")
    fresh_momentum = None
    try:
        fresh_momentum = collect_equity_momentum(expected)
    except Exception as exc:
        print("Equity momentum refresh failed:", str(exc)[:180], file=sys.stderr)
        fresh_momentum = {"errors": {"refresh": str(exc)[:180]}}
    result["equityMomentum"] = merge_monthly_momentum(
        previous_momentum, fresh_momentum, MOMENTUM_TICKERS, expected, formal,
        effective, valid_through, expiration)
    print("ETF formal month", formal, "validated",
          sum(bool(a.get("official")) for a in result["equityMomentum"]["assets"].values()),
          "/", len(MOMENTUM_TICKERS), flush=True)
    result["riskMonitor"] = monitor(histories, (prior or {}).get("riskMonitor"))
    try:
        result["riskMonitor"]["cape"] = cape_data(histories.get("sp500", []))
        c = result["riskMonitor"]["cape"]
        print("CAPE verified", len(c["history"]), c["asof"], c["value"], "estimate", c["estimate"], flush=True)
    except Exception as exc:
        result["riskMonitor"]["errors"].append("CAPE: " + str(exc)[:300])
        old_cape = (prior or {}).get("riskMonitor", {}).get("cape")
        if old_cape:
            result["riskMonitor"]["cape"] = {**old_cape, "stale": True}
    if result["riskMonitor"]["errors"]:
        print("Risk monitor warnings:", result["riskMonitor"]["errors"], flush=True)
    if not result["indices"]:
        # The user sees a clear data-unavailable message; never invent market values.
        result["status"] = "unavailable"
    else:
        result["status"] = "ok" if len(result["indices"]) == len(SPECS) and not result["errors"] else "partial"
    OUT.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("Saved", OUT, result["status"], flush=True)
    if result["status"] == "unavailable":
        raise SystemExit("No usable index data. Check source errors above; marked update as FAILED.")

if __name__ == "__main__":
    main()
