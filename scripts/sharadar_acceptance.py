"""Read-only, bounded subscription probes. Never log URL, response body, token, or data values."""
import csv, io, json, os, urllib.parse, urllib.request, urllib.error
from datetime import date, timedelta

BASE = "https://api.sharadar.com/v1.0/data/"
key = os.environ.get("SHARADAR_API_KEY", "").strip()
if not key:
    raise SystemExit("SHARADAR_API_KEY missing or empty; check exact secret name.")
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
opener = urllib.request.build_opener(NoRedirect())
def request(table, params):
    url = BASE + table + "?" + urllib.parse.urlencode({"api_key": key, **params})
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent":"private-workbench-acceptance/1.0"}), timeout=25) as r:
            return r.status, r.read(2_000_000)
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception as e:
        return type(e).__name__, b""

def probe(table, label, required, **params):
    status, payload = request(table, {"format":"csv", "limit":20, **params})
    result = {"table":table,"probe":label,"http":status,"rows":0,"missing_fields":required}
    if status == 200:
        try:
            reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
            columns = set(reader.fieldnames or [])
            rows = list(reader)
            result["rows"] = len(rows)
            result["missing_fields"] = sorted(set(required)-columns)
            dates = [r.get("date","") for r in rows if len(r.get("date",""))>=10]
            if dates:
                result["sample_date_range"] = [min(dates),max(dates)]
        except Exception:
            result["parse_error"] = True
    result["passed"] = status==200 and result["rows"]>0 and not result["missing_fields"] and not result.get("parse_error")
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return result["passed"]

checks = [
    ("stocks","pre2006_non_dow",["ticker","date","close","closeadj","closeunadj","volume"],dict(ticker="AMZN",**{"from":"1999-01-01","to":"1999-01-31"})),
    ("daily","early_valuation",["ticker","date","marketcap","pe","pb","ps","evebitda"],dict(ticker="AMZN",**{"from":"2000-01-01","to":"2000-01-31"})),
    ("fundamentals","early_as_reported",["ticker","date","dimension","netinc","revenue"],dict(ticker="AMZN",dimension="ARQ",**{"from":"1999-01-01","to":"2001-01-01"})),
    ("funds","early_spy",["ticker","date","closeadj","closeunadj","volume"],dict(ticker="SPY",**{"from":"1999-01-01","to":"1999-01-31"})),
    ("funds","non_sample_etf",["ticker","date","closeadj","closeunadj","volume"],dict(ticker="QQQ",**{"from":"2000-01-01","to":"2000-01-31"})),
    ("stocks","delisted_history",["ticker","date","closeadj"],dict(ticker="LEH",**{"from":"2008-08-01","to":"2008-09-30"})),
    ("tickers","identity",["ticker"],dict(ticker="AMZN")),
    ("actions","corporate_actions",["ticker","date"],dict(ticker="AAPL",**{"from":"1999-01-01","to":"2021-01-01"})),
    ("sp500","historical_membership",["ticker","date"],dict(**{"from":"1999-01-01","to":"1999-12-31"})),
    ("stocks","recent_data",["ticker","date","closeadj"],dict(ticker="AMZN",**{"from":str(date.today()-timedelta(days=14)),"to":str(date.today())})),
]
results = [probe(t,l,c,**p) for t,l,c,p in checks]
# HEAD-like authorization probe: do not follow temporary bulk URL, do not save raw archives.
for table in ("stocks","funds","fundamentals","daily","actions","sp500","tickers"):
    status, _ = request(table, {"years":"full"})
    print(json.dumps({"table":table,"probe":"full_bulk_redirect","http":status,"redirect_issued":status in (301,302,303,307,308)}),flush=True)
print("Passed %d/%d bounded query probes; this is not full data coverage or license verification." % (sum(results),len(results)))
if not all(results):
    raise SystemExit(1)
