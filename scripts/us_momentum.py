"""Monthly short-only signals for the study's equity ETFs."""
from bisect import bisect_right
from calendar import monthrange
from datetime import date
from math import fsum, isfinite, prod, sqrt


def three_month_signal(day, prices, cash_rates, sessions, month_ends):
    """Use adjusted closes and daily DTB3, with a one-session availability lag."""
    index = sessions.index(day)
    current = date.fromisoformat(day)
    year, month = divmod(current.year * 12 + current.month - 1 - 3, 12)
    month += 1
    anchor_day = monthrange(year, month)[1] if day in month_ends else min(
        current.day, monthrange(year, month)[1]
    )
    anchor = date(year, month, anchor_day).isoformat()
    start = bisect_right(sessions, anchor) - 1
    if start < 0 or any(d not in prices for d in sessions[start:index + 1]):
        return None
    rate_dates = sorted(cash_rates)
    daily_cash = []
    for i in range(start + 1, index + 1):
        observed = bisect_right(rate_dates, sessions[i - 1]) - 1
        if observed < 0:
            return None
        observed_date = rate_dates[observed]
        if (date.fromisoformat(sessions[i]) - date.fromisoformat(observed_date)).days > 7:
            return None
        daily_cash.append(1 + cash_rates[observed_date] / 100 / 261)
    cash = prod(daily_cash) - 1
    threshold = prices[sessions[start]] * (1 + cash)
    excess = prices[day] / prices[sessions[start]] - 1 - cash
    return {
        "date": day, "anchor": sessions[start], "excess": excess,
        "price": prices[day], "threshold": threshold,
        "position": "short" if excess < 0 else "cash",
        "effective": sessions[index + 1] if index + 1 < len(sessions) else None,
    }


def annualized_excess_volatility(day, prices, cash_rates, sessions):
    """Bias-corrected exponentially weighted volatility, center of mass 60."""
    end = bisect_right(sessions, day) - 1
    rate_dates = sorted(cash_rates)
    observations = []
    for i in range(end, 0, -1):
        previous, current = sessions[i - 1], sessions[i]
        before, after = prices.get(previous), prices.get(current)
        rate_index = bisect_right(rate_dates, previous) - 1
        if not before or not after or rate_index < 0:
            break
        rate_day = rate_dates[rate_index]
        if (date.fromisoformat(current) - date.fromisoformat(rate_day)).days > 7:
            break
        excess = after / before - 1 - cash_rates[rate_day] / 100 / 261
        if not isfinite(excess):
            break
        observations.append(excess)
    if len(observations) < 60:
        return None
    weights = [(60 / 61) ** i for i in range(len(observations))]
    total = fsum(weights)
    mean = fsum(w * x for w, x in zip(weights, observations)) / total
    variance = fsum(w * (x - mean) ** 2 for w, x in zip(weights, observations))
    correction = total - fsum(w * w for w in weights) / total
    volatility = sqrt(261 * variance / correction)
    return volatility if volatility > 0 and isfinite(volatility) else None


def equity_momentum(prices, cash_rates, sessions, month_ends, asof):
    eligible = [d for d in sessions if d <= asof]
    if not eligible:
        return None
    day = eligible[-1]
    preview = three_month_signal(day, prices, cash_rates, sessions, month_ends)
    official = None
    triggered = None
    previous = None
    for end in (d for d in eligible if d in month_ends):
        official = three_month_signal(end, prices, cash_rates, sessions, month_ends)
        if official is None:
            previous, triggered = None, None
            continue
        if official["position"] == "cash":
            triggered = None
        elif previous == "cash":
            triggered = end
        previous = official["position"]
    if official is not None:
        official["annualizedVolatility"] = annualized_excess_volatility(
            official["date"], prices, cash_rates, sessions
        )
    return {"official": official, "preview": preview, "triggered": triggered}


def reinvested_closes(rows, distributions):
    """Build a dividend-reinvested series scaled to the last unadjusted close."""
    adjusted = {}
    previous = None
    value = None
    for day, close in rows:
        if close <= 0 or (previous is not None and not 0.65 <= close / previous <= 1.35):
            raise ValueError("Unresolved split or invalid ETF close")
        value = close if previous is None else value * (close + distributions.get(day, 0)) / previous
        adjusted[day] = value
        previous = close
    if value is None:
        raise ValueError("Missing ETF closes")
    return {day: level * previous / value for day, level in adjusted.items()}
