"""Session-bound index snapshot validation; no investment strategy rules."""
from datetime import datetime, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo

def completed_session_window(now=None):
    import exchange_calendars
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("timezone-aware now required")
    ny_date = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    cal = exchange_calendars.get_calendar("XNYS")
    session = cal.date_to_session(ny_date, direction="previous")
    if now < cal.session_close(session).to_pydatetime() + timedelta(minutes=20):
        session = cal.previous_session(session)
    next_session = cal.next_session(session)
    deadline = cal.session_close(next_session).to_pydatetime() + timedelta(minutes=20)
    return session.date().isoformat(), deadline.isoformat()

def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)

def complete_index(snapshot, key, expected):
    """A coherent close, dates and MA200, with an exact-session Nasdaq replay."""
    if not isinstance(snapshot, dict) or snapshot.get("asof") != expected:
        return False
    recent = snapshot.get("recent")
    if not isinstance(recent, list) or len(recent) < 220:
        return False
    try:
        previous = ""
        for row in recent:
            d, v = row["d"], row["v"]
            if (datetime.strptime(d, "%Y-%m-%d").date().isoformat() != d
                    or d <= previous or not _finite(v) or v <= 0):
                return False
            previous = d
        price, avg = snapshot.get("price"), snapshot.get("ma200")
        if (previous != expected or not _finite(price) or not _finite(avg)
                or abs(recent[-1]["v"] - price) > .02
                or abs(sum(row["v"] for row in recent[-200:]) / 200 - avg) > .15):
            return False
        if key == "nasdaq" and (snapshot.get("decisions") or {}).get("asof") != expected:
            return False
    except (TypeError, KeyError, ValueError, AttributeError):
        return False
    return True

def trusted_prior_index(prior, key, expected):
    """Never upgrade a legacy failed snapshot based on its date alone."""
    prior = prior or {}
    x = (prior.get("indices") or {}).get(key)
    if not complete_index(x, key, expected) or x.get("stale") or "旧缓存" in x.get("source", ""):
        return None
    explicit = x.get("validatedSession") == expected and bool(x.get("validatedAt"))
    legacy = (prior.get("status") == "ok" and not prior.get("errors")
              and "validatedSession" not in x and bool(prior.get("updatedAt")))
    if not explicit and not legacy:
        return None
    return {**x, "validatedSession": expected,
            "validatedAt": x.get("validatedAt") or prior["updatedAt"],
            "stale": False, "refreshState": "retained_same_session"}


def monthly_session_window(expected):
    """Most recent completed month end, its effective session, and expiration."""
    import exchange_calendars
    cal = exchange_calendars.get_calendar("XNYS")
    day = datetime.fromisoformat(expected).date()
    end_of_month = (day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    month_end = cal.date_to_session(end_of_month.isoformat(), direction="previous")
    if month_end.date() > day:
        previous_end = day.replace(day=1) - timedelta(days=1)
        formal = cal.date_to_session(previous_end.isoformat(), direction="previous")
        next_end = month_end
    else:
        formal = month_end
        following_month = end_of_month + timedelta(days=1)
        following_end = (following_month.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        next_end = cal.date_to_session(following_end.isoformat(), direction="previous")
    return (formal.date().isoformat(), cal.next_session(formal).date().isoformat(),
            (cal.session_close(next_end).to_pydatetime() + timedelta(minutes=20)).isoformat())
