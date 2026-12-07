"""Nasdaq Composite close-based strategy replay using the existing price feed."""
from math import prod, sqrt
from statistics import stdev


CRISES = (
    ("2000-09-01", "2002-10-09"), ("2007-10-09", "2009-03-09"),
    ("2010-04-23", "2010-07-02"), ("2011-04-29", "2011-10-03"),
    ("2018-09-20", "2018-12-24"), ("2020-02-19", "2020-03-23"),
    ("2022-01-03", "2022-10-12"), ("2025-02-19", "2025-04-08"),
)


def nasdaq_decisions(rows, averages, short_start=None):
    dates, prices = zip(*rows)
    entry = None
    cooldown = None
    result = None
    short = None
    short_cooldown = None
    trades = []
    returns = {}
    prior_position = None
    applied_position = None
    for i in range(219, len(rows)):
        price = prices[i]
        average = averages[i]
        rising = average > averages[i - 20]
        deviation = price / average - 1
        daily = [prices[j] / prices[j - 1] - 1 for j in range(i - 59, i + 1)]
        acute_limit = 2 * sqrt(5) * stdev(daily)
        five_day = price / prices[i - 5] - 1
        if price > average:
            cooldown = None
        deep_level = min(-0.10, cooldown - 0.05) if cooldown is not None else -0.10
        deep = rising and deviation <= deep_level
        event = None
        if entry is not None:
            if i == entry + 20:
                event = "expiry"
                if price <= average:
                    cooldown = deviation
                entry = None
        elif deep:
            event = "entry"
            entry = i
        acute = price > average and rising and five_day < -acute_limit
        if price > average:
            short_cooldown = None
        short_level = min(-0.10, short_cooldown - 0.05) if short_cooldown is not None else -0.10
        short_event = None
        exit_reason = None
        if short:
            kind, opened = short
            if kind == "acute":
                if price > sum(prices[i - 4:i]) / 4:
                    exit_reason = "ma5"
                elif price <= prices[opened] * 0.85:
                    exit_reason = "stop"
            if i - opened >= 20 and exit_reason is None:
                exit_reason = "duration"
            if exit_reason:
                if kind == "deep" and price <= average:
                    short_cooldown = deviation
                trades.append({
                    "kind": kind, "entry": dates[opened], "exit": dates[i],
                    "gross": price / prices[opened] - 1, "exitReason": exit_reason,
                })
                short_event = "exit"
                short = None
        elif short_start is None or dates[i] >= short_start:
            if acute or (rising and deviation <= short_level):
                short = ("acute" if acute else "deep", i)
                short_event = "entry"
        if applied_position is not None:
            turnover = int(applied_position != prior_position)
            gross = 1 + (price / prices[i - 1] - 1) * applied_position
            returns[dates[i]] = (gross, gross * (1 - turnover * 0.0005))
        prior_position = applied_position
        applied_position = int(entry is not None or price > average)
        result = {
            "asof": dates[i],
            "target": "long" if entry is not None or price > average else "cash",
            "deepEvent": event,
            "deepSignalDate": dates[entry] if entry is not None else None,
            "deepSessionsRemaining": entry + 20 - i if entry is not None else None,
            "deepThreshold": average * (1 + deep_level),
            "baseDeepThreshold": average * 0.9,
            "cooldown": cooldown,
            "rising": rising,
            "acuteCandidate": acute,
            "acuteThreshold": prices[i - 5] * (1 - acute_limit),
            "acuteLimit": acute_limit,
            "fiveDayReturn": five_day,
        }
    if result is not None:
        result["crises"] = []
        price_by_date = dict(rows)
        for first, last in CRISES:
            if first not in returns or last not in returns:
                continue
            window = [value for day, value in returns.items() if first < day <= last]
            result["crises"].append({
                "first": first, "last": last,
                "buyHold": price_by_date[last] / price_by_date[first] - 1,
                "gross": prod(value[0] for value in window) - 1,
                "net": prod(value[1] for value in window) - 1,
            })
        result["shortTerm"] = {
            "position": short[0] if short else "cash",
            "entryDate": dates[short[1]] if short else None,
            "event": short_event,
            "exitReason": exit_reason,
            "deepThreshold": average * (1 + min(-0.10, short_cooldown - 0.05)
                                        if short_cooldown is not None else 0.90),
            "tradeCount": len(trades),
            "recentTrades": trades[-12:],
        }
    return result
