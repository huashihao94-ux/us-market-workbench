"""No-network boundary tests for the two ETF schedules."""
import datetime as dt, os, tempfile, pathlib
from zoneinfo import ZoneInfo
os.environ.setdefault("RUNNER_TEMP", tempfile.gettempdir())
from etf_us_history_collect import completed_sessions, NY
SH=ZoneInfo("Asia/Shanghai")
UTC=dt.timezone.utc
def now(y,m,d,h=7,minute=0):
    return dt.datetime(y,m,d,h,minute,tzinfo=SH).astimezone(NY)
assert now(2026,12,30).hour==18
assert now(2026,7,2).hour==19
assert completed_sessions([{"date":"2026-12-29","close":"16:00"}],now(2026,12,30))==["2026-12-29"]
assert completed_sessions([{"date":"2026-07-01","close":"16:00"}],now(2026,7,2))==["2026-07-01"]
assert completed_sessions([{"date":"2026-12-29","close":"16:00"}],dt.datetime(2026,12,29,16,59,tzinfo=NY))==[]
assert completed_sessions([{"date":"2026-11-27","close":"13:00"}],dt.datetime(2026,11,27,14,tzinfo=NY))==["2026-11-27"]
assert completed_sessions([{"date":"2026-12-24","close":"13:00"}],now(2026,12,26))==["2026-12-24"]
assert now(2026,12,30).astimezone(UTC).strftime("%H:%M")=="23:00"
assert now(2026,12,30).astimezone(SH).date()-dt.timedelta(days=1)==dt.date(2026,12,29)
for p in ("etf-history.yml","etf-us-history.yml"):
    s=(pathlib.Path(__file__).resolve().parents[1]/".github/workflows"/p).read_text()
    assert "cron: '0 23 * * 1-5'" in s
    assert "[ETF schedule-only]" in s
    assert "steps.collect_data.outputs.unchanged != 'true'" in s
print("ETF schedule boundary tests passed: winter, summer, unfinished close, early close, holiday, UTC and unchanged guards")
