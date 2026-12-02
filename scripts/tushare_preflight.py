"""Small, one-day Tushare contract check. No historical backfill.

Only non-price summary metadata is saved. Do not put secrets, licensed rows, or
unredacted exception strings in the public repository.
"""
import datetime as dt
import inspect
import json
import os
import re
from pathlib import Path

import tushare as ts


OUTPUT = Path(os.environ.get("PREFLIGHT_OUTPUT", "tushare-preflight-status.json"))
TOKEN = os.environ.get("TUSHARE_TOKEN", "").strip()
DAY = "20170103"
REQUESTS = [
    ("trade_cal", dict(exchange="SSE", start_date=DAY, end_date=DAY, is_open="1"), 1, True),
    ("stock_basic", dict(list_status="L", fields="ts_code,name,list_date,delist_date,industry"), 1000, True),
    ("daily", dict(trade_date=DAY, fields="ts_code,trade_date,close,pre_close,amount"), 1000, True),
    ("daily_basic", dict(trade_date=DAY, fields="ts_code,total_mv,pe_ttm,pb,dv_ttm"), 1000, True),
    ("adj_factor", dict(trade_date=DAY, fields="ts_code,adj_factor"), 1000, True),
    ("stock_st", dict(trade_date=DAY, fields="ts_code,trade_date"), 0, False),
]


def categorize(error):
    # Do not publish a full exception; it may contain sensitive material.
    msg = str(error).lower()
    if "timeout" in msg or "timed out" in msg:
        return "timeout"
    if "积分" in msg or "权限" in msg or "permission" in msg:
        return "permission"
    if "频次" in msg or "rate limit" in msg or "too many" in msg:
        return "rate_limit"
    if "token" in msg or "authentication" in msg or "unauthorized" in msg:
        return "authentication"
    if "not found" in msg or "无数据" in msg:
        return "missing_data"
    return "other"


def main():
    report = dict(
        generatedAt=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        sampleTradeDate=DAY,
        mode="one-day-metadata-only",
        historicalDatabaseBuilt=False,
        accountTokenOrPricesPublished=False,
        checks=[],
    )
    try:
        sig = inspect.signature(ts.pro_api)
        report["sdkProApiParameters"] = list(sig.parameters)  # Public SDK metadata only.
        report["secretInjected"] = bool(TOKEN)  # Never publish the secret itself.
        if not TOKEN:
            raise RuntimeError("SECRET_NOT_VISIBLE_TO_WORKFLOW")
        if "token" not in sig.parameters:
            raise RuntimeError("SDK_SIGNATURE_NO_TOKEN_PARAMETER")
        api = ts.pro_api(TOKEN)  # Supported positional-token call.
    except Exception as error:
        report["state"] = "init_failed"
        report["initErrorType"] = type(error).__name__
        report["initErrorCategory"] = categorize(error)
        report["initDiagnosticCode"] = (
            "missing_workflow_secret" if not TOKEN else
            "sdk_parameter_mismatch" if "token" not in report.get("sdkProApiParameters", []) else
            "sdk_init_exception")
        report["initStep"] = "pro_api(token)"
        OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Preflight initialization failed:", type(error).__name__, categorize(error))
        return False

    all_required_ok = True
    for endpoint, params, minimum, required in REQUESTS:
        try:
            rows = api.query(endpoint, **params)
            if rows is None or not hasattr(rows, "columns"):
                raise ValueError("Missing dataframe")
            n = len(rows)
            if n < minimum:
                raise ValueError("Insufficient data rows for sample")
            report["checks"].append(dict(endpoint=endpoint, state="pass", rows=n, required=required))
            print(endpoint, "OK; returned", n, "records for a contract check")
        except Exception as error:
            report["checks"].append(dict(endpoint=endpoint, state="fail",
                    errorType=type(error).__name__, errorCategory=categorize(error),
                    required=required))
            all_required_ok = all_required_ok and not required
            print(endpoint, "FAILED:", type(error).__name__, categorize(error))
    report["state"] = "pass" if all_required_ok else "failed"
    report["optionalGaps"] = [x["endpoint"] for x in report["checks"]
                              if x["state"] == "fail" and not x["required"]]
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return all_required_ok


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
