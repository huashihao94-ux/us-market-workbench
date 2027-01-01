"""One public CSI 300 close/rolling PE snapshot. No paid data, historical downloads or account data."""
import datetime as dt
import json
import math
import pathlib
import time
import urllib.parse
import urllib.request

BEIJING = dt.timezone(dt.timedelta(hours=8))
URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
OUT = pathlib.Path("momo-csi300-latest.json")


def finite_positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def read_previous(path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def snapshot(payload, end):
    if payload.get("success") is not True or not isinstance(payload.get("data"), list):
        raise ValueError("CSI 300 data response invalid")
    rows = []
    for r in payload["data"]:
        if r.get("indexCode") != "000300" or not finite_positive(r.get("close")):
            continue
        try:
            date = dt.datetime.strptime(str(r.get("tradeDate")), "%Y%m%d").date()
        except (TypeError, ValueError):
            continue
        if date <= end:
            rows.append((date, r))
    if not rows:
        raise ValueError("No dated valid CSI 300 close")
    date, row = max(rows, key=lambda x: x[0])
    pe = row.get("peg")
    return {"indexCode":"000300", "date":date.isoformat(), "close":row["close"],
            "pe_ttm":pe if finite_positive(pe) else None,
            "source":"China Securities Index official rolling PE and close"}


def fetch(end):
    params = urllib.parse.urlencode({"indexCode": "000300",
        "startDate": (end-dt.timedelta(days=20)).strftime("%Y%m%d"),
        "endDate":end.strftime("%Y%m%d")})
    req = urllib.request.Request(URL+"?"+params, headers={"Accept":"application/json", "User-Agent":"Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return snapshot(json.load(response), end)


def main():
    now = dt.datetime.now(BEIJING)
    # Wait for official close, never allow intraday data to generate a signal.
    end = now.date() if now.hour >= 16 else now.date()-dt.timedelta(days=1)
    prev = read_previous(OUT)
    if prev.get("date") == end.isoformat() and finite_positive(prev.get("pe_ttm")):
        print("Already published valid official close:", prev["date"])
        return
    for attempt in range(2):
        try:
            result = fetch(end)
            break
        except Exception:
            if attempt == 1:
                raise
            time.sleep(3)
    if result["date"] < prev.get("date", ""):
        raise ValueError("Refusing to regress the source trading date")
    if result["date"] == prev.get("date") and finite_positive(prev.get("pe_ttm")) and result["pe_ttm"] is None:
        print("Same-date PE missing; previous verified snapshot retained")
        return
    if result == prev:
        print("No new official trading session:", result["date"])
        return
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print("Published official close and PE:", result["date"], result["close"], result["pe_ttm"])


if __name__ == "__main__":
    main()
