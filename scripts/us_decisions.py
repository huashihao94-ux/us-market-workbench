"""Nasdaq Composite close-based strategy replay using the existing price feed."""
from math import sqrt
from statistics import stdev


def nasdaq_decisions(rows, averages):
    dates, prices = zip(*rows)
    entry = None
    cooldown = None
    result = None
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
            "acuteCandidate": price > average and rising and five_day < -acute_limit,
            "acuteThreshold": prices[i - 5] * (1 - acute_limit),
            "acuteLimit": acute_limit,
            "fiveDayReturn": five_day,
        }
    return result
