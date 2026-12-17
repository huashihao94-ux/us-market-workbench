"""Conservative cash-only terminal-return validator; never infer deal terms."""
import datetime as dt
from collections import Counter, defaultdict
import math
import re
from dataclasses import dataclass

SEC_FILING = re.compile(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[A-Za-z0-9_.-]+")
CASH_EVENTS = {"acquisitioncash", "acquisitionby", "delisted", "mergerto"}
VAL_CANCELLED_DIVIDEND_RELEASE = "https://investors.sherwin-williams.com/press-releases/press-release-details/2017/SHERWIN-WILLIAMS-COMPLETES-ACQUISITION-OF-VALSPAR---CREATES-THE-GLOBAL-LEADER-IN-PAINT-AND-COATINGS/"


@dataclass(frozen=True)
class ReviewedClosing:
    ticker: str
    identity: str
    last_trade: dt.date
    effective: dt.date
    amount_usd: float
    completion_filing: str
    confirmed_exchange_dates: tuple = ()
    effective_before_open: bool = False
    public_ticker: str | None = None
    cancelled_dividend: tuple | None = None
    use_raw_entry_only: bool = False
    review_hold_reason: str | None = None
    independent_cash_evidence: tuple | None = None  # exact entry date, acquirer filing, distribution filing
    terminal_dividend: tuple | None = None  # record, USD/unit, window end, independently safe entry cutoff


def non_cash_action_pairs(actions, terms):
    """Strip only fully paired ticker metadata tied to documented closing dates.

    Sharadar ACTIONS documents tickerchangefrom/tickerchangeto as paired
    symbol metadata, not cash distributions or exchange consideration.
    https://sharadar.com/docs/actions
    """
    by_day=defaultdict(Counter)
    allowed_dates={terms.last_trade,terms.effective,*terms.confirmed_exchange_dates}
    taxonomy={"tickerchangefrom","tickerchangeto"}
    for day,code,value in actions:
        if code in taxonomy and day in allowed_dates and (value is None or value==0):
            by_day[day][code]+=1
    paired={day for day,counts in by_day.items()
            if counts==Counter({"tickerchangefrom":1,"tickerchangeto":1})}
    return [(day,code,value) for day,code,value in actions
            if not (day in paired and code in taxonomy and (value is None or value==0))]


def reviewed_cash_raw_result(db, entry, exit, ticker, terms):
    """Use exact raw entry only when evidence pins documented exchange dates.

    Any other event after entry close needs separate audited treatment.
    """
    if not terms.confirmed_exchange_dates:
        return (None, "raw_exchange_dates_unconfirmed")
    dates = {terms.last_trade, terms.effective, *terms.confirmed_exchange_dates}
    metadata = db.execute("""SELECT last_date FROM execution_identity
        WHERE ticker=? AND id=? AND first_date<=?""", [ticker,terms.identity,entry]).fetchall()
    if len(metadata)!=1 or metadata[0][0] not in dates:
        return (None, "raw_final_date_or_identity_mismatch")
    quotes = db.execute("""SELECT try_cast(closeunadj AS DOUBLE)
        FROM stocks WHERE ticker=? AND try_cast(date AS DATE)=?""", [ticker,entry]).fetchall()
    if len(quotes)!=1 or quotes[0][0] is None or not math.isfinite(quotes[0][0]) or quotes[0][0]<=0:
        return (None, "raw_entry_quote_invalid_or_non_unique")
    actions = db.execute("""SELECT try_cast(date AS DATE),lower(trim(action)),try_cast(value AS DOUBLE)
        FROM actions WHERE trim(ticker)=?
        AND try_cast(date AS DATE)>? AND try_cast(date AS DATE)<=?""",[ticker,entry,exit]).fetchall()
    actions = non_cash_action_pairs(actions,terms)
    other = [(day,code,value) for day,code,value in actions if code not in CASH_EVENTS]
    if terms.cancelled_dividend is not None and terms.terminal_dividend is not None:
        return (None, "raw_contradictory_dividend_terms")
    extra = 0.0
    if terms.terminal_dividend is not None:
        record, extra, window_end, entry_cutoff = terms.terminal_dividend
        # Only a firmly established entitlement of the original holding.
        # Do not treat the announced payment window as an exact payment date.
        if not (entry <= entry_cutoff < record == terms.last_trade < terms.effective <= window_end < exit
                and math.isfinite(extra) and extra > 0):
            return (None, "raw_terminal_dividend_not_eligible")
    documented = terms.cancelled_dividend or (
        terms.terminal_dividend[:2] if terms.terminal_dividend else None)
    if other:
        if documented is None or len(other)!=1:
            return (None, "raw_other_window_action_unresolved")
        day,code,value=other[0]
        event_day,event_amount=documented
        if (code!="dividend" or day!=event_day or value is None or
                not math.isclose(value,event_amount,rel_tol=0,abs_tol=.0001)):
            return (None, "raw_dividend_action_mismatch")
    cash = [(day,value) for day,code,value in actions if code=="acquisitioncash"]
    if not cash:
        evidence = terms.independent_cash_evidence
        if evidence is None:
            return (None, "raw_cash_action_missing")
        evidenced_entry, acquirer_filing, distribution_filing = evidence
        filings = (terms.completion_filing, acquirer_filing, distribution_filing)
        # The issuer and acquirer both filed the cash-only close. VAL's
        # acquirer additionally confirmed the announced June distribution was
        # cancelled; its vendor ex-date precedes the exact last-trade entry.
        # Do not generalize this exception to other dividend or election cases.
        cancelled_val = (terms.public_ticker=="VAL" and
            terms.cancelled_dividend==(dt.date(2017,5,30),.37) and
            entry==dt.date(2017,5,31) and terms.last_trade==entry and
            terms.effective==dt.date(2017,6,1) and terms.effective_before_open and
            terms.amount_usd==113.0 and distribution_filing==VAL_CANCELLED_DIVIDEND_RELEASE)
        source_ok = (SEC_FILING.fullmatch(terms.completion_filing) and
                     SEC_FILING.fullmatch(acquirer_filing) and
                     (cancelled_val or SEC_FILING.fullmatch(distribution_filing)))
        if (entry != evidenced_entry or entry != terms.last_trade or terms.effective <= entry
                or (terms.cancelled_dividend is not None and not cancelled_val) or terms.terminal_dividend is not None
                or len(set(filings)) != len(filings) or not source_ok
                or acquirer_filing.split("/")[6] == terms.completion_filing.split("/")[6]):
            return (None, "raw_independent_evidence_not_applicable")
    elif len(cash)!=1:
        return (None, "raw_cash_action_non_unique")
    if cash and cash[0][0] not in dates:
        return (None, "raw_cash_action_outside_documented_dates")
    if cash and cash[0][1] is None:
        return (None, "raw_cash_action_without_amount")
    if cash and not math.isclose(cash[0][1],terms.amount_usd,rel_tol=0,abs_tol=.0001):
        return (None, "raw_cash_amount_mismatch")
    value = (terms.amount_usd+extra)/quotes[0][0]-1
    return (value, None) if math.isfinite(value) and -1 <= value <= 2 else (None, "raw_return_out_of_bounds")


def reviewed_cash_from_entry(db, entry, exit, ticker, terms):
    return reviewed_cash_raw_result(db, entry, exit, ticker, terms)[0]

def check_cash_exit(db, entry, exit, ticker, identity, terms):
    """Use reviewed closing evidence for one exact share class; fail closed.

    Caller verifies actual closing, class and cash-only USD terms from the filing.
    This routine checks agreement with the archive, not the contents of that filing.
    The raw final close only converts cash to the quote series' adjusted basis.
    """
    if terms is None or terms.review_hold_reason or (terms.ticker, terms.identity) != (ticker, identity):
        return None
    last_is_valid=(entry <= terms.last_trade < terms.effective or
                   terms.use_raw_entry_only and entry < terms.last_trade == terms.effective)
    if not (last_is_valid and
            (terms.effective < exit or terms.effective == exit and terms.effective_before_open)):
        return None
    if not SEC_FILING.fullmatch(terms.completion_filing) or not (
        math.isfinite(terms.amount_usd) and terms.amount_usd > 0
    ):
        return None
    if terms.cancelled_dividend is not None or terms.terminal_dividend is not None or terms.use_raw_entry_only:
        return reviewed_cash_from_entry(db, entry, exit, ticker, terms)
    found = db.execute(
        "SELECT last_date FROM execution_identity WHERE ticker=? AND id=? AND first_date<=?",
        [ticker, identity, entry],
    ).fetchall()
    if found != [(terms.last_trade,)]:
        return reviewed_cash_from_entry(db, entry, exit, ticker, terms)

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
        SELECT try_cast(date AS DATE), lower(trim(action)), try_cast(value AS DOUBLE)
        FROM actions WHERE trim(ticker)=?
        AND try_cast(date AS DATE) >= ? AND try_cast(date AS DATE) <= ?
        """, [ticker, terms.last_trade, exit]).fetchall()
    actions = non_cash_action_pairs(actions,terms)
    if any(action not in CASH_EVENTS for _, action, _ in actions):
        return None
    # Sharadar stamps acquisition terms on the final trade date, not closing.
    cash = [(day, value) for day, action, value in actions if action == "acquisitioncash"]
    if len(cash) != 1 or cash[0][0] != terms.last_trade or cash[0][1] is None:
        return None
    if not math.isclose(cash[0][1], terms.amount_usd, rel_tol=0, abs_tol=0.0001):
        return None
    # The cash proceeds remain cash until the original scheduled exit.
    value = (last_adj / entry_adj) * (terms.amount_usd / last_raw) - 1
    if not math.isfinite(value) or not -1 <= value <= 2:
        return None
    return value
