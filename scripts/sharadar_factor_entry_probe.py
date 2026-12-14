"""Probe exact-date SIP quotes without recording vendor observations or case-level data."""
from collections import Counter
from datetime import date, datetime, time
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from sharadar_private_read import restore

NY = ZoneInfo("America/New_York")

def valid_bar(rows, day):
    if not isinstance(rows, list) or len(rows) != 1:
        return False
    try:
        bar = rows[0]
        stamp = datetime.fromisoformat(bar["t"])
        value = float(bar["c"])
        return (stamp.tzinfo is not None and stamp.astimezone(NY).date() == day
                and math.isfinite(value) and value > 0 and int(bar["v"]) > 0)
    except (AttributeError, TypeError, ValueError, KeyError, OverflowError):
        return False

def probe(ticker, day, headers):
    query = urlencode(dict(timeframe="1Day", adjustment="raw", feed="sip",
        start=datetime.combine(day, time.min, NY).isoformat(),
        end=datetime.combine(day, time(23,59,59), NY).isoformat(),
        asof=day.isoformat(), limit=4))
    try:
        req = Request(f"https://data.alpaca.markets/v2/stocks/{ticker}/bars?{query}",
                      headers=headers)
        with urlopen(req, timeout=12) as res:
            data = json.load(res)
        if data.get("symbol") != ticker or data.get("next_page_token"):
            return "symbol_or_page_ambiguous"
        bars = data.get("bars")
        if not bars:
            return "provider_returned_no_bars"
        if not isinstance(bars,list) or len(bars)!=1:
            return "unexpected_bar_count"
        return "candidate_bar" if valid_bar(bars, day) else "invalid_exact_bar"
    except HTTPError as exc:
        return f"http_{exc.code}"
    except (URLError, TimeoutError, OSError, ValueError, TypeError, AttributeError):
        return "request_failed"

# Reviewed issuer name, common-share ticker and final dates come from closing
# filings. Never strip a vendor suffix without the independent name/date check.
REVIEWED_ALIASES = (
    ("TE", "teco energy", date(2016,6,30)),
    ("VAL", "valspar", date(2017,5,31)),
)

def public_symbol(row, day):
    token = row["ticker"]
    if re.fullmatch(r"[A-Z]{1,5}", token):
        return token
    names = {re.sub(r"[^a-z0-9]+", " ", str(x.get("name", "")).lower()).strip()
             for x in row["identities"]}
    for symbol, prefix, last in REVIEWED_ALIASES:
        if (re.fullmatch(symbol+r"[0-9]+",token) and day<=last and names
                and all(name == prefix or name.startswith(prefix+" ") or
                        name.startswith("the "+prefix+" ") for name in names)):
            return symbol
    return None

def main(root):
    restore(root / "replay.enc", root / "replay.json")
    rows = json.loads((root / "replay.json").read_text())["anomalyRecords"]
    (root / "replay.json").unlink()
    missing = [r for r in rows if not r["entry_present"]]
    if len(rows) != 64 or len(missing) != 7:
        raise ValueError("locked baseline mismatch")
    key = os.environ.get("ALPACA_API_KEY")
    secret = os.environ.get("ALPACA_SECRET_KEY")
    counts = Counter()
    states = Counter()
    candidates = []
    for row in missing:
        day = date.fromisoformat(row["entry_date"])
        if day < date(2016,1,1):
            counts["before_provider_coverage"] += 1
        elif not re.fullmatch(r"[A-Z]{1,5}", row["ticker"]):
            counts["requires_public_historical_symbol_mapping"] += 1
        elif len({str(x["permaticker"]) for x in row["identities"]}) != 1:
            counts["ambiguous_baseline_identity"] += 1
        else:
            symbol=public_symbol(row,day)
            if symbol is None:
                counts["requires_public_historical_symbol_mapping"] += 1
            else:
                candidates.append((symbol,day))
    counts["eligible_symbol_dates"] = len(candidates)
    control = "credentials_unavailable"
    if key and secret:
        headers={"APCA-API-KEY-ID":key,"APCA-API-SECRET-KEY":secret}
        control=probe("SPY",date(2017,6,1),headers)
        if control == "candidate_bar":
            for ticker,day in candidates:
                status=probe(ticker,day,headers)
                states[status]+=1
                if status in {"http_401","http_403","http_429"}:
                    break
    print(json.dumps({"baseline_missing_entries":len(missing),"eligible_counts":dict(counts),
        "sip_control":control,"probe_counts":dict(states),
        "interpretation":"Candidate raw bars only; independently match historical issuer, class, venue and adjusted return before using. No trades repaired."}))

if __name__ == "__main__":
    main(Path(sys.argv[1]))
