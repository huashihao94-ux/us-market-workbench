"""Conservative cash-only terminal-return validator; never infer deal terms."""
import datetime as dt
import math
import re
from dataclasses import dataclass

SEC_FILING = re.compile(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[A-Za-z0-9_.-]+")
CASH_EVENTS = {"acquisitioncash", "delisting", "halted"}


@dataclass(frozen=True)
class ReviewedClosing:
    ticker: str
    identity: str
    last_trade: dt.date
    effective: dt.date
    amount_usd: float
    completion_filing: str


def check_cash_exit(db, entry, exit, ticker, identity, terms):
    """Use reviewed closing evidence for one exact share class; fail closed.

    Caller verifies actual closing, class and cash-only USD terms from the filing.
    This routine checks agreement with the archive, not the contents of that filing.
    The raw final close only converts cash to the quote series' adjusted basis.
    """
    if terms is None or (terms.ticker, terms.identity) != (ticker, identity):
        return None
    if not (entry <= terms.last_trade < terms.effective <= exit):
        return None
    if not SEC_FILING.fullmatch(terms.completion_filing) or not (
        math.isfinite(terms.amount_usd) and terms.amount_usd > 0
    ):
        return None
    found = db.execute(
        "SELECT last_date FROM execution_identity WHERE ticker=? AND id=? AND first_date<=?",
        [ticker, identity, entry],
    ).fetchall()
    if found != [(terms.last_trade,)]:
        return None

    rows = db.execute("""
        SELECT try_cast(date AS DATE), try_cast(closeadj AS DOUBLE),
               try_cast(closeunadj AS DOUBLE)
        FROM stocks WHERE ticker=? AND try_cast(date AS DATE) IN (?,?)
        """, [ticker, entry, terms.last_trade]).fetchall()
    quotes = {day: (adjusted, raw) for day, adjusted, raw in rows}
    if len(quotes) != len(rows) or set(quotes) != {entry, terms.last_trade}:
        return None
    entry_adj = quotes[entry][0]
    last_adj, last_raw = quotes[terms.last_trade]
    if not all(x is not None and math.isfinite(x) and x > 0 for x in (entry_adj, last_adj, last_raw)):
        return None
    actions = db.execute("""
        SELECT try_cast(date AS DATE), lower(trim(action))
        FROM actions WHERE trim(ticker)=?
        AND try_cast(date AS DATE) > ? AND try_cast(date AS DATE) <= ?
        """, [ticker, terms.last_trade, exit]).fetchall()
    if any(action not in CASH_EVENTS for _, action in actions):
        return None
    if sum(day == terms.effective and action == "acquisitioncash" for day, action in actions) != 1:
        return None
    # The cash proceeds remain cash until the original scheduled exit.
    value = (last_adj / entry_adj) * (terms.amount_usd / last_raw) - 1
    if not math.isfinite(value) or not -1 <= value <= 2:
        return None
    return value
