"""Replay the V2 same-list full-stock account for verified input sessions.

The caller must supply the audited V2 monthly lists, complete exchange sessions,
and directional trade eligibility at each close. This module does not infer
eligibility from a missing vendor record or promote observation lists to V2.
"""
from collections import deque
from dataclasses import dataclass
from math import floor, isfinite, sqrt
from statistics import stdev


@dataclass(frozen=True)
class Mark:
    gross_return: float
    can_buy: bool
    can_sell: bool


@dataclass(frozen=True)
class Session:
    date: str
    marks: dict[str, Mark]
    delistings: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Signal:
    date: str
    execution: str
    stocks: tuple[str, ...]


FEE = .001


def target_exposure(returns):
    """Account warm-up and half-up 10-point rounding from the V2 guide."""
    if len(returns) < 60 or not all(isfinite(x) for x in list(returns)[-60:]):
        return 1., None
    volatility = stdev(list(returns)[-60:]) * sqrt(252)
    raw = min(1., max(.2, .15 / volatility)) if volatility else 1.
    return floor(10 * raw + .5) / 10, volatility


def reset_orders(holdings, cash, targets):
    assets = cash + sum(holdings.values())
    codes = sorted(holdings.keys() | targets.keys())
    budget = assets
    for _ in range(5):
        budget = assets - FEE * sum(
            abs(targets.get(code, 0.) * budget - holdings.get(code, 0.)) for code in codes
        )
    delta = {code: targets.get(code, 0.) * budget - holdings.get(code, 0.) for code in codes}
    return (
        {code: value for code, value in delta.items() if value > 0},
        {code: -value for code, value in delta.items() if value < 0},
    )


def validate_plan(sessions, signals):
    dates = [session.date for session in sessions]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("Verified sessions must be unique and strictly increasing")
    order = {day: index for index, day in enumerate(dates)}
    if not signals or len({signal.date for signal in signals}) != len(signals):
        raise ValueError("A unique set of audited monthly signals is required")
    for signal in signals:
        if len(signal.stocks) != 20 or len(set(signal.stocks)) != 20:
            raise ValueError("The V2 list must contain 20 distinct securities")
        if signal.date not in order or signal.execution not in order or order[signal.execution] != order[signal.date] + 1:
            raise ValueError("Execution must be on the next verified session")
    if dates[0] != min(signal.date for signal in signals):
        raise ValueError("Start at the initial verified signal, without an invented account history")


def replay_full_stock(sessions, signals, exposure_by_execution=None):
    """Return monthly V2 exposures and daily fee-after account audit."""
    validate_plan(sessions, signals)
    by_execution = {signal.execution:signal for signal in signals}
    by_signal = {signal.date:signal for signal in signals}
    cash = previous_nav = 1.
    holdings, buys, sells = {}, {}, {}
    returns = deque(maxlen=60)
    daily, monthly = [], []
    first_execution = min(by_execution)
    for session in sessions:
        for code in session.delistings:
            holdings.pop(code, None)
            buys.pop(code, None)
            sells.pop(code, None)
        signal = by_execution.get(session.date)
        if signal:
            if set(signal.stocks) & session.delistings:
                raise ValueError("An audited target contains a security delisted at execution")
            target = 1. if exposure_by_execution is None else exposure_by_execution[session.date]
            if not .2 <= target <= 1.: raise ValueError('Invalid exposure')
            buys, sells = reset_orders(holdings, cash, dict.fromkeys(signal.stocks, target/20))
        required = sum(buys.values()) * 1.10 * (1 + FEE)
        codes = set(holdings) | buys.keys() | sells.keys()
        marks = {}
        for code in sorted(codes):
            mark = session.marks.get(code)
            if mark is None or not isfinite(mark.gross_return) or mark.gross_return <= 0:
                raise ValueError(f"Unverified valuation or trading state: {session.date} {code}")
            marks[code] = mark
            for positions in (holdings, sells, buys):
                if code in positions:
                    positions[code] *= mark.gross_return

        cash_open = cash
        sold = bought = 0.
        for code in sorted(sells):
            if marks[code].can_sell:
                amount = min(sells[code], holdings.get(code, 0.))
                holdings[code] = holdings.get(code, 0.) - amount
                sells[code] -= amount
                sold += amount
        cash += sold * (1 - FEE)
        scale = min(1., max(0., cash) / required) if required else 0.
        for code in sorted(buys):
            mark = marks[code]
            if mark.can_buy and mark.gross_return <= 1.10 + 1e-10:
                amount = buys[code] * scale
                holdings[code] = holdings.get(code, 0.) + amount
                buys[code] -= amount
                bought += amount
        cash -= bought * (1 + FEE)
        for positions in (holdings, sells, buys):
            for code in [code for code,value in positions.items() if value <= 1e-14]:
                positions.pop(code, None)
        from math import isclose
        if (not isclose(cash, cash_open + sold - bought - FEE*(sold+bought),rel_tol=1e-10,abs_tol=1e-12)
                or any(amount < -1e-12 for amount in holdings.values())):
            raise ValueError("Cash, fees or position accounting inconsistent")
        nav = cash + sum(holdings.values())
        if cash < -1e-10 or not isfinite(nav) or nav <= 0:
            raise ValueError(f"Invalid full-stock account on {session.date}")
        if session.date >= first_execution:
            returns.append(nav / previous_nav - 1)
        daily.append(dict(date=session.date,nav=nav,cash=cash,stockWeight=sum(holdings.values())/nav,
                          dailyReturn=nav/previous_nav-1,holdings=holdings.copy(),buyOrders=buys.copy(),sellOrders=sells.copy(),fees=FEE*(sold+bought),
                          bought=bought,sold=sold,pendingBuy=sum(buys.values()),pendingSell=sum(sells.values())))
        previous_nav = nav
        if session.date in by_signal and exposure_by_execution is None:
            target,volatility = target_exposure(returns)
            monthly.append(dict(signal=session.date,execution=by_signal[session.date].execution,
                                officialTarget=target,annualizedVolatility=volatility,
                                windowDays=len(returns)))
    return monthly, daily


def compare_month(official, observation):
    """Reconcile named lists and exposure only for matching signal dates."""
    if official["signal"] != observation["signal"]:
        raise ValueError("Cannot compare across signal dates")
    reference = set(official["stocks"])
    observed = set(observation["stocks"])
    target = official["officialTarget"]
    estimate = observation.get("observationTarget")
    return dict(signal=official["signal"],overlap=len(reference & observed),
                onlyV2=sorted(reference-observed),onlyObservation=sorted(observed-reference),
                exposureDifferencePoints=None if estimate is None else round((target-estimate)*100,8))


def replay_both(sessions, signals):
    """Use one official list and only the full account to set risk targets."""
    monthly, full = replay_full_stock(sessions, signals)
    targets = {m["execution"]:m["officialTarget"] for m in monthly}
    _, risk = replay_full_stock(sessions, signals, targets)
    return monthly, full, risk


def direction(close, preclose, upper, lower, status, quoted, halted, prior_basis, date):
    """PDF 12.2: status already mapped; None means unknown."""
    if not quoted or halted or date.replace("-","") in ("20160104","20160107") or not isfinite(close) or close<=0:
        return False,False
    def boundary(price, sign):
        if price is not None and isfinite(price) and price>0:
            return close>=price-.0049 if sign>0 else close<=price+.0049
        if status is not None: return False
        if preclose is None or not isfinite(preclose) or preclose<=0:
            raise ValueError("Cannot infer missing limit boundary")
        return any(abs(close-floor(preclose*(1+sign*p)*100+.50000001)/100)<=.00001 for p in (.05,.10,.20,.30))
    return bool(prior_basis and status not in (2,3) and not boundary(upper,1)), bool(status not in (5,6) and not boundary(lower,-1))
