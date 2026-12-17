"""Select public SEC closing-filing links for manual review of private replay leads."""
import datetime as dt
from collections import Counter
import json
import math
import os
import pathlib
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import duckdb
from sharadar_private_read import attach, restore


def cik_from_sec_url(value):
    if not value:
        return None
    url = urlparse(value.strip())
    if url.scheme not in ("http", "https") or url.netloc not in ("www.sec.gov", "sec.gov", "data.sec.gov"):
        return None
    fields = parse_qs(url.query)
    ciks = fields.get("CIK", fields.get("cik", []))
    if not ciks:
        match = re.search(r"/(?:Archives/edgar/data/|submissions/CIK)(\d+)(?:/|\.json|$)", url.path)
        ciks = [match[1]] if match else []
    if len(ciks) == 1 and re.fullmatch(r"\d{1,10}", ciks[0]) and int(ciks[0]):
        return f"{int(ciks[0]):010d}"
    return None


def closing_filings(cik, event, records):
    """Item 2.01 means a completed transaction, not necessarily the target deal."""
    results = []
    for form, items, filed, accession, document in zip(*(records.get(k, []) for k in
          ("form", "items", "filingDate", "accessionNumber", "primaryDocument"))):
        if form != "8-K" or "2.01" not in re.split(r"[;,\s]+", items or ""):
            continue
        days = (dt.date.fromisoformat(filed) - event).days
        if not 0 <= days <= 8:
            continue
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession):
            continue
        if not re.fullmatch(r"[\w.-]+\.(?:htm|html|txt)", document, re.ASCII):
            continue
        results.append((days, f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"))
    return sorted(set(results))


PROVEN_CIKS = {"0000055067", "0001043604", "0000098246", "0001390844", "0001096385", "0000090185", "0000102741", "0000894253", "0000811669", "0000318819", "0001051719", "0001356104", "0000791915", "0001110783", "0001079577", "0001079023", "0000831967", "0000909109"}
# Closing terms found; distributions / execution gates need their own investigation.
REVIEWED_SEPARATELY = {"0001011659", "0000350563", "0000949699", "0000086144", "0000858339", "0000887207", "0000046738", "0000357261", "0000045379", "0000911421", "0000310569"}

# Issuer-specific common-stock boundaries; the preferred classes and
# successor securities must not inherit the original common stock result.
ENTRY_TERMINATION = {
    "0000038074": ("FRX", "2014-07-01", True,
        "https://www.sec.gov/Archives/edgar/data/38074/000119312514259565/d749194d8k.htm"),
    "0000357261": ("FPC", "2000-11-30", False,
        "https://www.sec.gov/Archives/edgar/data/17797/000102140800003862/0003.txt"),
    # Delaware-certified Article SIXTH: effective 09:00 local, before the NYSE open.
    "0000899652": ("CIN", "2006-04-03", True,
        "https://www.sec.gov/Archives/edgar/data/899652/000110465906023115/a06-8599_18k.htm"),
    "0001527469": ("ATH", "2022-01-01", False,
        "https://www.sec.gov/Archives/edgar/data/1858681/000185868122000045/apo-20220630.htm"),
}

def missing_entry_gate(ticker, entry_date, last_price, evidence):
    expected, closure, preopen, _ = evidence
    if not re.fullmatch(re.escape(expected)+r"[0-9]*", ticker):
        return "class_or_historical_symbol_requires_review"
    entry, last, end = map(dt.date.fromisoformat, (entry_date, last_price, closure))
    if last >= entry or last > end or (preopen and last == end):
        return "archive_last_price_conflicts_with_no_fill"
    if entry > end or (entry == end and preopen):
        return "terminal_before_scheduled_buy"
    if entry == end:
        return "effective_intraday_boundary_requires_review"
    return "entry_precedes_merger_check_true_quotes"

def _check_entry_gate():
    frx=ENTRY_TERMINATION["0000038074"]
    assert missing_entry_gate("FRX", "2014-07-01", "2014-06-30", frx)=="terminal_before_scheduled_buy"
    assert missing_entry_gate("FRX", "2014-07-01", "2014-07-01", frx)=="archive_last_price_conflicts_with_no_fill"
    assert missing_entry_gate("ATH-PA", "2022-01-03", "2021-12-31", ENTRY_TERMINATION["0001527469"])=="class_or_historical_symbol_requires_review"
    assert missing_entry_gate("CIN", "2006-04-03", "2006-03-31", ENTRY_TERMINATION["0000899652"])=="terminal_before_scheduled_buy"

def fraction_cash_sensitivity(entry,exit,price,exchange_units=463):
    """Bound the old-share normalized variation; not assumed original trade sizes."""
    def calc(n):
        fraction=((n*exchange_units)%1000)/1000
        bp=fraction*abs(price-exit)/(n*entry)*10000
        return math.ceil(bp)
    return {"boundBpsIfAtLeast100PredecessorShares":math.ceil(.999*abs(price-exit)/(100*entry)*10000),
            "ceilAbsDifferenceBpsForIllustrativeLots":{str(n):calc(n) for n in (10,100,1000)},
            "actualOriginalLotKnown":False,"formalReturnComputed":False}

def _check_fraction_cash_math():
    test=fraction_cash_sensitivity(100,100,120)
    assert test["ceilAbsDifferenceBpsForIllustrativeLots"]=={"10":126,"100":6,"1000":0}
    assert test["boundBpsIfAtLeast100PredecessorShares"]==20
    assert fraction_cash_sensitivity(100,100,100)["boundBpsIfAtLeast100PredecessorShares"]==0

def unverified_dividend_case_band(entry_quote, supported_value, increment):
    if not (math.isfinite(entry_quote) and entry_quote>0 and supported_value>0 and increment>0):
        raise ValueError("invalid inputs to isolated trade comparison")
    bps=increment/entry_quote*10000
    difference=((supported_value+increment)/entry_quote-supported_value/entry_quote)*10000
    if not math.isclose(bps,difference,rel_tol=1e-10):
        raise AssertionError("isolated incremental dividend mismatch")
    return [10*math.floor(bps/10),10*math.ceil(bps/10)]

def main(root):
    assert unverified_dividend_case_band(40.0,42.0,.237)==[50,60]
    _check_entry_gate()
    restore(root / "replay.enc", root / "replay.json")
    snapshot = json.loads((root / "replay.json").read_text())
    anomalies = snapshot["anomalyRecords"]
    settled = snapshot.get("verifiedCashCases", [])
    unresolved = {(row["ticker"], row["month"]) for row in anomalies}
    verified = {(row["ticker"], row["month"]) for row in settled}
    if (len(unresolved) != len(anomalies) or len(verified) != len(settled)
            or unresolved & verified or snapshot["expectedMonths"] != 312
            or len({row["month"] for row in anomalies}) != snapshot["expectedMonths"]-snapshot["validMonths"]):
        raise ValueError("unexpected baseline anomaly reconciliation")
    report = {"originalCases": len(unresolved)+len(verified), "baselineValidMonths": snapshot["validMonths"], "remainingCases": len(anomalies), "filingCandidates": [], "secLookupUnavailable":0, "secErrorCounts":{},
              "publicIssuerLookup":None,
              "note": "Public SEC filings to review. No payout or case is certified by this scan."}
    db = duckdb.connect()
    attach(db, root, "tickers")
    candidates = set()
    month_counts = Counter(row['month'] for row in anomalies)
    fresh_near_boundary=set()
    cash_boundary_counts=Counter()
    for row in anomalies:
        if not row["entry_present"] or row["exit_present"]:
            continue
        codes = row.get("actionLeads", [])
        if any(v["action"] in {"acquisitionstock","acquisitionelectcash","acquisitionelectstock"} for v in codes):
            continue
        dates = {v["date"] for v in codes if v["action"] == "acquisitioncash"}
        identities = {str(v["permaticker"]).strip() for v in row["identities"]}
        if len(identities) != 1 or len(dates) != 1:
            continue
        event = dt.date.fromisoformat(next(iter(dates)))
        meta = db.execute("""SELECT DISTINCT secfilings,try_cast(lastpricedate AS DATE) FROM tickers
                WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)=?
                AND trim(permaticker)=?""", [row["ticker"], next(iter(identities))]).fetchall()
        all_ciks={cik_from_sec_url(url) for url,_ in meta}
        price_ends={d for _,d in meta if d is not None}
        if len(all_ciks)==1 and None not in all_ciks and len(price_ends)==1:
            lag=(next(iter(price_ends))-event).days
            if abs(lag)<=3 and month_counts[row["month"]]==1:
                cash_boundary_counts[str(lag)]+=1
                cik=next(iter(all_ciks))
                if lag and cik not in PROVEN_CIKS and cik not in REVIEWED_SEPARATELY and cik!="0001062379":
                    fresh_near_boundary.add(cik)
        ciks = {cik_from_sec_url(url) for url, stamp in meta if stamp==event}
        if len(ciks) == 1 and None not in ciks:
            cik = next(iter(ciks))
            if cik not in PROVEN_CIKS and cik not in REVIEWED_SEPARATELY:
                event = dt.date.fromisoformat(next(iter(dates)))
                candidates.add((month_counts[row["month"]]==1, event, cik))
    report["cashClosingBoundarySearch"]={
        "singleGapUniqueIssuerLastPriceLagsDays":dict(cash_boundary_counts),
        "additionalPublicIssuerDirectories":[f"https://data.sec.gov/submissions/CIK{cik}.json"
                                             for cik in sorted(fresh_near_boundary)],
        "offsetDoesNotProveSettlementOrPromoteCase":True,
    }
    # Exact dates and class identity only; public directory links do not
    # certify that an entry really traded. Keep private symbols out of logs.
    missing_buy_ciks=set()
    buy_gate_counts=Counter()
    termination_counts=Counter()
    reviewed_sources=set()
    for row in anomalies:
        if row["entry_present"]:
            continue
        identities={str(v.get("permaticker") or "").strip() for v in row["identities"]}-{""}
        if len(identities)!=1:
            buy_gate_counts["non_unique_identity"]+=1
            continue
        found=db.execute("""SELECT DISTINCT secfilings, CAST(lastpricedate AS VARCHAR) FROM tickers
            WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(permaticker)=?
            AND trim(ticker)=?""",[next(iter(identities)),row["ticker"]]).fetchall()
        ciks={cik_from_sec_url(url) for url, _ in found}
        if len(ciks)!=1 or None in ciks:
            buy_gate_counts["no_unique_public_cik"]+=1
            continue
        cik=next(iter(ciks))
        if cik in {"0000909109","0000350563","0000102741"}:
            buy_gate_counts["previously_reviewed_termination_issuer"]+=1
            continue
        buy_gate_counts["unique_public_cik_remaining"]+=1
        missing_buy_ciks.add(cik)
        evidence=ENTRY_TERMINATION.get(cik)
        if evidence:
            reviewed_sources.add(evidence[-1])
            stamps={stamp for _,stamp in found}
            if len(stamps)!=1 or not all(stamps):
                termination_counts["missing_or_conflicting_archive_last_date"]+=1
            else:
                termination_counts[missing_entry_gate(row["ticker"],row["entry_date"],next(iter(stamps)),evidence)]+=1
    report["missingEntryPublicDirectory"]=[f"https://data.sec.gov/submissions/CIK{cik}.json"
                                          for cik in sorted(missing_buy_ciks)]
    report["missingEntryIdentityEvidenceCounts"]=dict(buy_gate_counts)
    report["newEntryTerminationEvidenceCounts"]=dict(termination_counts)
    if "0000899652" in missing_buy_ciks:
        reviewed_sources.add("https://psc.ky.gov/pscscf/2011%20cases/2011-00124/20110404_duke_application_volume_3_of_4.pdf#page=38")
    report["reviewedTerminationPublicSources"]=sorted(reviewed_sources)
    attach(db, root, "actions")
    attach(db, root, "stocks")
    payment_cases = {"PRE": ("2016-03", {"acquisitioncash": (137.50,), "dividend": (3., .13)}),
                     "KSE": ("2007-08", {"acquisitioncash": (42.,), "dividend": (.237,)}),
                     "BUD": ("2008-11", {"acquisitioncash": (70.,), "dividend": (.37,)})}
    payments={}
    for symbol,(month,expected) in payment_cases.items():
        cases=[row for row in anomalies if re.fullmatch(symbol+r"[0-9]*",row["ticker"]) and row["month"]==month
                   and row["entry_present"] and not row["exit_present"]]
        if len(cases)!=1:
            payments[symbol]={"matchingReplayCases":len(cases)}
            continue
        row=cases[0]
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1:
            payments[symbol]={"identityUnresolved":True}
            continue
        events=db.execute("""SELECT lower(trim(action)),try_cast(value AS DOUBLE)
                 FROM actions WHERE trim(ticker)=? AND try_cast(date AS DATE)>try_cast(? AS DATE)
                 AND try_cast(date AS DATE)<=try_cast(? AS DATE)""",
                 [row["ticker"],row["entry_date"],row["exit_date"]]).fetchall()
        matched={}
        for typ,amounts in expected.items():
            matched[typ]={"matchingPublicAmounts":[sum(v is not None and math.isclose(v,k,rel_tol=0,abs_tol=.0001)
                           for code,v in events if code==typ) for k in amounts],
                          "archiveEventsOfType":sum(code==typ for code,_ in events)}
        payments[symbol]={"matchingReplayCases":1,"matchedAmounts":matched,
                          "otherActionTypes":dict(Counter(typ for typ,_ in events if typ not in expected)),
                          "archiveActionsEstablishPaymentDate":False}
    # KeySpan legally closed on Aug 24. This inventory tests the original
    # archived position and dates, not an owner cash-credit assumption.
    for row in anomalies:
        if not (re.fullmatch(r"KSE[0-9]*",row["ticker"]) and row["month"]=="2007-08"
                and row["entry_present"] and not row["exit_present"]):
            continue
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1:
            continue
        meta=db.execute("""SELECT DISTINCT secfilings FROM tickers
            WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)=?
            AND trim(permaticker)=?""",[row["ticker"],next(iter(ids))]).fetchall()
        if {cik_from_sec_url(url) for url, in meta}!={"0001062379"}:
            continue
        e,x=row["entry_date"],row["exit_date"]
        dates=db.execute("""SELECT lower(trim(action)),CAST(try_cast(date AS DATE) AS VARCHAR)
            FROM actions WHERE trim(ticker)=? AND try_cast(date AS DATE)
            BETWEEN DATE '2007-08-01' AND DATE '2007-10-01'
            AND ((lower(trim(action))='acquisitioncash' AND abs(try_cast(value AS DOUBLE)-42)<.0001)
                OR (lower(trim(action))='dividend' AND abs(try_cast(value AS DOUBLE)-.237)<.0001))""",
            [row["ticker"]]).fetchall()
        quote=db.execute("""SELECT try_cast(closeunadj AS DOUBLE) FROM stocks
            WHERE trim(ticker)=? AND try_cast(date AS DATE)=try_cast(? AS DATE)""",[row["ticker"],e]).fetchall()
        payments["KSE"].update(commonIdentityVerified=True,originalBuyAfterRegularDividendExDate=e>"2007-07-09",
            originalBuyBeforeClosing=e<"2007-08-24",scheduledSellAfterClosing=x>"2007-08-24",
            singleGapMonth=month_counts[row["month"]]==1,
            archiveDatedTerms=[{"type":t,"offsetFromClosingDays":(dt.date.fromisoformat(d)-dt.date(2007,8,24)).days,
                                "afterScheduledSell":d>x} for t,d in sorted(set(dates))],
            rawEntryVerified=len(quote)==1 and quote[0][0] is not None and math.isfinite(quote[0][0]) and quote[0][0]>0,
            identifiedCashCreditDate=False)
        # Accept neither timing treatment here. Compare the size of only the
        # stub's potential effect as a non-production, single-trade audit.
        if (payments["KSE"]["rawEntryVerified"]
                and payments["KSE"]["originalBuyAfterRegularDividendExDate"]
                and payments["KSE"]["originalBuyBeforeClosing"]
                and payments["KSE"]["scheduledSellAfterClosing"]):
            entry=quote[0][0]
            low=42.0/entry-1
            high=(42.0+.237)/entry-1
            impact=(high-low)*10_000
            assert math.isclose(impact,.237/entry*10_000,rel_tol=1e-10)
            payments["KSE"]["stubInclusionGrossTradeImpactTenBpBand"]=[
                10*math.floor(impact/10),10*math.ceil(impact/10)]
            payments["KSE"]["sensitivityOnlyNotPortfolioReturn"]=True
    # PartnerRe 8-K (CIK 911421) establishes Mar 18 closing, 137.50
    # consideration and separate 3.00 and 0.13 rights. The last component's
    # credit date is not asserted here. Compare trade window and raw quote only.
    for row in anomalies:
        if not (re.fullmatch(r"PRE[0-9]*",row["ticker"]) and row["month"]=="2016-03"
                and row["entry_present"] and not row["exit_present"]):
            continue
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1:
            continue
        meta=db.execute("""SELECT DISTINCT secfilings FROM tickers WHERE lower("table")
                           IN ('stocks','sep','sharadar/sep') AND trim(ticker)=? AND trim(permaticker)=?""",
                        [row["ticker"],next(iter(ids))]).fetchall()
        if {cik_from_sec_url(u) for u, in meta}!={"0000911421"}:
            continue
        cls=dt.date(2016,3,18)
        action_dates=db.execute("""SELECT DISTINCT CAST(try_cast(date AS DATE) AS VARCHAR)
                       FROM actions WHERE trim(ticker)=? AND lower(trim(action))='acquisitioncash'
                         AND abs(try_cast(value AS DOUBLE)-137.50)<.0001
                         AND try_cast(date AS DATE) BETWEEN DATE '2016-03-01' AND DATE '2016-04-30'""",
                      [row["ticker"]]).fetchall()
        quote=db.execute("""SELECT try_cast(closeunadj AS DOUBLE) FROM stocks
                             WHERE trim(ticker)=? AND try_cast(date AS DATE)=try_cast(? AS DATE)""",
                         [row["ticker"],row["entry_date"]]).fetchall()
        payments["PRE"].update(partnerReCommonIdentityVerified=True,
            originalEntryPriorToClosing=row["entry_date"]<cls.isoformat(),
            replayExitAfterClosing=row["exit_date"]>cls.isoformat(),
            originalRawEntryQuoteVerified=len(quote)==1 and quote[0][0] is not None
                and math.isfinite(quote[0][0]) and quote[0][0]>0,
            vendorCashActionDaysRelativeToClosing=[(dt.date.fromisoformat(d)-cls).days for d, in action_dates]
                if len(action_dates)==1 else [],
            specialDividendPaidAtClosingConfirmedInQ1Release=True,
            stubDividendEntitlementConfirmedPaymentDateUnverified=True)

        if (payments["PRE"]["originalRawEntryQuoteVerified"] and row["entry_date"]<cls.isoformat()<row["exit_date"]):
            payments["PRE"]["unverifiedDividendGrossTradeImpactTenBpBand"]=unverified_dividend_case_band(quote[0][0],140.50,.13)
            payments["PRE"]["sensitivityOnlyNotPortfolioReturn"]=True

    # Old Anheuser-Busch common is not the later same-symbol InBev ADR.
    # SEC 10-Q 000095013708013472 establishes $0.37, record Nov 10,
    # payable Dec 9 even if merger closes first. Owner accrual is not
    # freely reinvestable cash. Audit dates/identity only, without changing returns.
    for row in anomalies:
        if not (re.fullmatch(r"BUD[0-9]*",row["ticker"]) and row["month"]=="2008-11"
                and row["entry_present"] and not row["exit_present"]):
            continue
        identities={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(identities)!=1:
            continue
        meta=db.execute("""SELECT DISTINCT secfilings FROM tickers WHERE lower("table")
                       IN ('stocks','sep','sharadar/sep') AND trim(ticker)=? AND trim(permaticker)=?""",
                       [row["ticker"],next(iter(identities))]).fetchall()
        if {cik_from_sec_url(url) for url, in meta}!={"0000310569"}:
            continue
        events=db.execute("""SELECT lower(trim(action)), CAST(try_cast(date AS DATE) AS VARCHAR),
                             try_cast(value AS DOUBLE) FROM actions WHERE trim(ticker)=?
                             AND try_cast(date AS DATE) BETWEEN DATE '2008-11-03' AND DATE '2008-12-09'""",
                          [row["ticker"]]).fetchall()
        # The issuer's actual legal closing date is independent of a vendor's
        # action stamp. Verify the signed session difference without releasing a quote.
        bud_cash_dates=[d for k,d,v in events if k=="acquisitioncash" and d and v is not None and math.isclose(v,70.)]
        sec_close=dt.date(2008,11,18)
        meta_dates=db.execute("""SELECT DISTINCT CAST(try_cast(lastpricedate AS DATE) AS VARCHAR)
          FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
          AND trim(ticker)=? AND trim(permaticker)=?""",[row["ticker"],next(iter(identities))]).fetchall()
        lag=[(dt.date.fromisoformat(d)-sec_close).days for d in bud_cash_dates]
        price_lag=[(dt.date.fromisoformat(d)-sec_close).days for d, in meta_dates if d]
        payments["BUD"].update(
            uniqueCashActionWithPublicAmount=len(lag)==1,
            vendorCashActionDaysRelativeToClosing=lag if len(lag)==1 else [],
            metadataLastPriceDaysRelativeToClosing=price_lag if len(price_lag)==1 else [],
            dividendRecordBeforeClosing=True,
            dividendNotReinvestableAtPlannedExit=row["exit_date"]<"2008-12-09")
        payments["BUD"].update(oldCommonIdentityVerified=True,
            originalEntryBeforePublicExDate=row["entry_date"]<"2008-11-06",
            plannedExitBeforeCashPayment=row["exit_date"]<"2008-12-09",
            # Issuer 8-K Item 3.03 confirms the legal terms. The archive's
            # action stamp is a separate reconciliation, never a public source.
            publicCashCloseConfirmed=True,
            archiveCashActionMatchesLegalCloseDate=any(k=="acquisitioncash" and d=="2008-11-18" and v is not None and math.isclose(v,70.) for k,d,v in events),
            archiveOriginalExDateConfirmed=any(k=="dividend" and d=="2008-11-06" and v is not None and math.isclose(v,.37) for k,d,v in events))
        bud_entry=db.execute("""SELECT try_cast(closeunadj AS DOUBLE) FROM stocks WHERE trim(ticker)=?
                         AND try_cast(date AS DATE)=try_cast(? AS DATE)""",[row["ticker"],row["entry_date"]]).fetchall()
        good_entry=len(bud_entry)==1 and bud_entry[0][0] is not None and math.isfinite(bud_entry[0][0]) and bud_entry[0][0]>0
        if good_entry and len(lag)==1 and row["entry_date"]<"2008-11-06"<"2008-11-18"<row["exit_date"]<"2008-12-09":
            payments["BUD"]["prePaymentReceivableGrossTradeImpactTenBpBand"]=unverified_dividend_case_band(bud_entry[0][0],70.,.37)
            payments["BUD"]["sensitivityOnlyNotPortfolioReturn"]=True
    # Post-close aggregate cash corroborates the distribution; neither this
    # statement nor the Q3 outstanding share count is a record-date ledger.
    proxy=723_043_267*.37/1e6
    assert abs(268-proxy)<1
    report["oldBudPostClosingDividendEvidence"]={
        "plannedExitPrecedesScheduledPayment":payments.get("BUD",{}).get("plannedExitBeforeCashPayment") is True,
        "issuerConfirmedExistingEntitlementAtClosing":True,"scheduledPayDate":"2008-12-09",
        "parentStatementAggregateCashPaidByAcquiredIssuerM":268,
        "approximationUsingQ3OutstandingSharesM":round(proxy,3),
        "aggregateCorroboratesAmountNotCreditDate":True,"strictCasePromoted":False,
        "externalBenchmarkMethodNotAuthorMethod":{
            "source":"https://assets.contentstack.io/v3/assets/bltabf2a7413d5a8f05/bltb7f7b7bd614e55a3/6a71c517e35d02a71403136d/CRSP_US_Stock_Databases_Guide_for_Flat_File_Format_2_0.pdf#page=21",
            "mayAlreadyIncludeDelistingReturn":True,
            "independentPermnoAndDistributionRowsVerified":False,
            "benchmarkIsNotCashAvailableAtExit":True},
        "sources":["https://www.sec.gov/Archives/edgar/data/310569/000095013708013967/c47821e8vk.htm",
                   "https://www.sec.gov/Archives/edgar/data/310569/000095013708013472/c47434e10vq.htm",
                   "https://www.ab-inbev.com/content/dam/universaltemplate/ab-inbev/investors/reports-and-filings/sec-filings/SEC_filings_20-F_1004.pdf#page=101"]}
    # Cameron: issuer filing confirms mixed consideration absent from the
    # archive search. Verify the replay boundary without promoting the return.
    cameron=Counter()
    cameron_sensitivity={}
    assert fraction_cash_sensitivity(100,100,120,716)["ceilAbsDifferenceBpsForIllustrativeLots"]=={"10":32,"100":12,"1000":0}
    for row in anomalies:
        if month_counts[row["month"]]!=1 or not row["entry_present"] or row["exit_present"]:
            continue
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1:
            continue
        urls=db.execute("""SELECT DISTINCT secfilings FROM tickers
            WHERE lower("table") IN ('stocks','sep','sharadar/sep')
            AND trim(ticker)=? AND trim(permaticker)=?""",
            [row["ticker"],next(iter(ids))]).fetchall()
        if {cik_from_sec_url(url) for url, in urls}!={"0000941548"}:
            continue
        cameron["singleGapMatchedIssuerPermanentIdentity"]+=1
        if not re.fullmatch(r"CAM(?:\d+)?",row["ticker"],re.ASCII):
            cameron["historicalCommonAliasNotProven"]+=1
            continue
        cameron["originalCommonTickerOrVendorNumericAlias"]+=1
        cameron["originalEntryBeforeLegalClose"]+=row["entry_date"]<"2016-04-01"
        cameron["entryOnLegalCloseDate"]+=row["entry_date"]=="2016-04-01"
        cameron["entryAfterLegalCloseDate"]+=row["entry_date"]>"2016-04-01"
        cameron["scheduledExitAtOrAfterClose"]+=row["exit_date"]>="2016-04-01"
        cameron["scheduledExitOnCloseDate"]+=row["exit_date"]=="2016-04-01"
        supported_quotes={}
        for label,sym,d in (("rawOriginalEntry",row["ticker"],row["entry_date"]),
                            ("rawSuccessorAtScheduledExit","SLB",row["exit_date"]),
                            ("rawContractFractionReference","SLB","2016-03-31")):
            quotes=db.execute("""SELECT try_cast(closeunadj AS DOUBLE) FROM stocks
                WHERE trim(ticker)=? AND try_cast(date AS DATE)=try_cast(? AS DATE)""",
                [sym,d]).fetchall()
            valid=len(quotes)==1 and quotes[0][0] is not None and math.isfinite(quotes[0][0]) and quotes[0][0]>0
            cameron[label]+=valid
            if valid:
                supported_quotes[label]=quotes[0][0]
        succ=db.execute("""SELECT DISTINCT trim(permaticker),secfilings FROM tickers
            WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)='SLB'
            AND try_cast(firstpricedate AS DATE)<=try_cast(? AS DATE)
            AND try_cast(lastpricedate AS DATE)>=try_cast(? AS DATE)""",
            [row["exit_date"],row["exit_date"]]).fetchall()
        cameron["datedSuccessorPermanentIdentityVerified"]+=(
            len({i for i,u in succ if i})==1 and {cik_from_sec_url(u) for i,u in succ}=={"0000087347"})
        if row["entry_date"]=="2016-04-01" and row["exit_date"]>"2016-04-01" and len(supported_quotes)==3 and cameron["datedSuccessorPermanentIdentityVerified"]==1:
            cameron_sensitivity=fraction_cash_sensitivity(
                supported_quotes["rawOriginalEntry"],supported_quotes["rawSuccessorAtScheduledExit"],
                supported_quotes["rawContractFractionReference"],716)
    report["cameronMixedMergerAudit"]={"archiveGates":dict(cameron),
        "publishedMergerTimeEastern":"18:00",
        "legalEventAfterOriginalEntrySessionClose":bool(cameron["entryOnLegalCloseDate"]),
        "researchFractionSensitivityOnly":cameron_sensitivity,
        "legalClose":"2016-04-01","cashPerShare":14.44,"successorSharesPerShare":0.716,
        "fractionUsesPriorNYSEBusinessDayClose":True,
        "originalLotAndDeliveryAtScheduledExitVerified":False,"formalRepair":False,
        "sources":["https://www.sec.gov/Archives/edgar/data/87347/000119312516528742/d172441d8k.htm",
                   "https://www.sec.gov/Archives/edgar/data/941548/000119312515379364/d27342ddefm14a.htm",
                   "https://investorcenter.slb.com/static-files/d87927c1-7073-4590-8c36-3f7655bc9d58#page=1"]}
    report["terminalDistributionAudit"]=payments
    # Prioritize traceable stock exchanges over repeatedly retrying cash
    # distributions without primary payment evidence. No successor is assumed.
    merger_groups = Counter()
    transfer_leads = set()
    independent_close_leads=set()
    independent_close_counts=Counter()
    for row in anomalies:
        if not row["entry_present"] or row["exit_present"]:
            continue
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1:
            merger_groups["non_unique_terminal_identity"]+=1
            continue
        typestamps=db.execute("""SELECT DISTINCT lower(trim(action)), CAST(try_cast(date AS DATE) AS VARCHAR)
                FROM actions WHERE trim(ticker)=? AND try_cast(date AS DATE)>try_cast(? AS DATE)
                  AND try_cast(date AS DATE)<=try_cast(? AS DATE)""",
                  [row["ticker"],row["entry_date"],row["exit_date"]]).fetchall()
        types={typ for typ,_ in typestamps}
        stock={"acquisitionstock","acquisitionelectstock"}&types
        cash={"acquisitioncash","acquisitionelectcash"}&types
        if not stock:
            merger_groups["cash_only_action" if cash else "no_explicit_cash_or_stock_action"]+=1
            if not cash and month_counts[row["month"]]==1:
                independent_close_counts["singleGapNoExplicitConsideration"]+=1
                issuer=db.execute("""SELECT DISTINCT secfilings,try_cast(lastpricedate AS DATE)
                    FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
                    AND trim(ticker)=? AND trim(permaticker)=?""",
                    [row["ticker"],next(iter(ids))]).fetchall()
                ciks={cik_from_sec_url(url) for url,_ in issuer}
                stamps={d for _,d in issuer}
                if len(ciks)!=1 or None in ciks or len(stamps)!=1 or None in stamps:
                    independent_close_counts["issuerOrLastDateUnresolved"]+=1
                    continue
                final=next(iter(stamps))
                if not row["entry_date"]<=final.isoformat()<=row["exit_date"]:
                    independent_close_counts["lastQuoteOutsideHoldingWindow"]+=1
                    continue
                entry=db.execute("""SELECT try_cast(closeunadj AS DOUBLE) FROM stocks
                    WHERE trim(ticker)=? AND try_cast(date AS DATE)=try_cast(? AS DATE)""",
                    [row["ticker"],row["entry_date"]]).fetchall()
                if not (len(entry)==1 and entry[0][0] is not None and
                        math.isfinite(entry[0][0]) and entry[0][0]>0):
                    independent_close_counts["unverifiedRawEntry"]+=1
                    continue
                independent_close_counts["verifiedEntryAndIssuerOnly"]+=1
                independent_close_leads.add((final,next(iter(ciks))))
            continue
        if cash or any(x.endswith("electstock") for x in stock):
            merger_groups["stock_and_cash_or_election"]+=1
            continue
        if "dividend" in types or "spinoff" in types or "split" in types:
            merger_groups["stock_action_with_extra_distribution_or_split"]+=1
            continue
        if types-{"acquisitionstock","delisted","acquisitionby","mergerto","tickerchangefrom","tickerchangeto"}:
            merger_groups["stock_action_other_event_unresolved"]+=1
            continue
        days={d for typ,d in typestamps if typ=="acquisitionstock"}
        if len(days)!=1:
            merger_groups["stock_action_timing_unresolved"]+=1
            continue
        meta=db.execute("""SELECT DISTINCT secfilings, CAST(lastpricedate AS VARCHAR)
                FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
                AND trim(ticker)=? AND trim(permaticker)=?""",
                [row["ticker"],next(iter(ids))]).fetchall()
        ciks={cik_from_sec_url(url) for url,_ in meta}
        last={d for _,d in meta}
        event=next(iter(days))
        if len(ciks)!=1 or None in ciks or len(last)!=1 or None in last:
            merger_groups["stock_action_without_unique_cik_or_last_date"]+=1
            continue
        if abs((dt.date.fromisoformat(event)-dt.date.fromisoformat(next(iter(last)))).days)>4:
            merger_groups["stock_action_not_near_final_quote"]+=1
            continue
        merger_groups["stock_action_public_research_leads"]+=1
        transfer_leads.add((month_counts[row["month"]]==1,event,next(iter(ciks))))
    report["independentClosingSearch"]={
        "counts":dict(independent_close_counts),
        "latestPublicIssuerDirectories":[f"https://data.sec.gov/submissions/CIK{cik}.json"
            for cik in list(dict.fromkeys(cik for _,cik in sorted(independent_close_leads,reverse=True)))[:5]],
        "noAssumedTerminalConsideration":True,
    }
    report["mciMergerPrimaryTerms"]={"cashPerShare":2.738,"successorSharesPerShare":0.5743,
        "separateDividendPaid":"2005-10-27","separateDividendNotPartOfMergerCash":True,"formalRepair":False,
        "sources":["https://www.sec.gov/Archives/edgar/data/732712/000119312506002317/dex99.htm",
                   "https://www.sec.gov/Archives/edgar/data/723527/000119312506001860/d10qa.htm"]}
    report["conectivMergerPublicTerms"]={"closingDate":"2002-08-01","electionDeadline":"2002-07-30T17:00:00-04:00",
        "classAndProrationMustBeVerified":True,"formalRepair":False,
        "sources":["https://www.sec.gov/Archives/edgar/data/1029590/000007973202000044/aug01-8k.pdf#page=2",
                   "https://www.sec.gov/Archives/edgar/data/79732/000007973202000023/jul25-pr.pdf#page=1"]}
    report["terminalActionGroups"]=dict(merger_groups)
    report["stockTransferPublicDirectory"]=[f"https://data.sec.gov/submissions/CIK{cik}.json"
                       for cik in list(dict.fromkeys(cik for _,_,cik in sorted(transfer_leads, reverse=True)))[:5]]
    report["stockTransferSingleGapLeads"]=sum(flag for flag,_,_ in transfer_leads)
    stock_cases = {
        # Issuer/target, successor, successor CIK, exchange, ratio. Dates and
        # pricing rows are checked against the original replay, never replacements.
        "CONECTIV": ("0001029590","POM","0001135971","2002-08-01",1.28205),
        "MCI": ("0000723527","VZ","0000732712","2006-01-06",.5743),
        "METAVANTE": ("0001399768","FIS","0001136893","2009-10-01",1.35),
        "IPALCO": ("0000728391","AES","0000874761","2001-03-27",.463),
        "ATH": ("0001527469","APO","0001858681","2022-01-01",1.149),
        # SEC 2003 closing filing: IAC's contemporary common traded as IACI;
        # the 2005 Expedia spin-off cannot be used as the predecessor.
        "EXPE_2003": ("0001095357","IACI","0000891103","2003-08-08",1.93875),
    }
    # Nasdaq confirms the legacy COHR merger closed before the July 1 open;
    # a positive archive mark cannot turn that day into a valid buy.
    coherent=Counter()
    for row in anomalies:
        if month_counts[row["month"]]!=1 or not row["entry_present"] or row["exit_present"]:
            continue
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1 or not re.fullmatch(r"COHR[0-9]*",row["ticker"]):
            continue
        meta=db.execute("""SELECT DISTINCT secfilings FROM tickers
            WHERE lower("table") IN ('stocks','sep','sharadar/sep')
             AND trim(ticker)=? AND trim(permaticker)=?""",[row["ticker"],next(iter(ids))]).fetchall()
        if {cik_from_sec_url(url) for url, in meta}!={"0000021510"}:
            continue
        coherent["singleGapLegacyIssuerIdentity"]+=1
        coherent["scheduledBuyBeforeClosure"]+=row["entry_date"]<"2022-07-01"
        coherent["scheduledBuyOnOrAfterBeforeOpenClosure"]+=row["entry_date"]>="2022-07-01"
        coherent["scheduledExitAfterClosure"]+=row["exit_date"]>"2022-07-01"
    report["legacyCoherentExchangeAudit"]={"archiveGates":dict(coherent),"formalRepair":False,
        "publicClosingBeforeMarketOpen":True,"cashPerShare":220,"successorSharesPerShare":0.91,
        "sources":["https://www.nasdaqtrader.com/TraderNews.aspx?id=eca2022-159",
                   "https://www.sec.gov/Archives/edgar/data/21510/000110465922076572/tm2220124d1_8k.htm"]}
    share_gate={}
    fraction_model={}
    ipalco_receipt={}

    _check_fraction_cash_math()
    def raw_quote_value(symbol, day):
        p=db.execute("""SELECT try_cast(closeunadj AS DOUBLE) FROM stocks
             WHERE trim(ticker)=? AND try_cast(date AS DATE)=?""",[symbol,day]).fetchall()
        return p[0][0] if len(p)==1 and p[0][0] is not None and math.isfinite(p[0][0]) and p[0][0]>0 else None
    for name,(old_cik,new_ticker,new_cik,close_date,ratio) in stock_cases.items():
        gates=Counter()
        for row in anomalies:
            if not row["entry_present"] or row["exit_present"]:
                continue
            chronology=(row["entry_date"]<close_date and (close_date<row["exit_date"] or
                    (name=="METAVANTE" and close_date==row["exit_date"])))
            if name not in {"METAVANTE","MCI","CONECTIV"} and not chronology:
                continue
            ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
            if len(ids)!=1:
                continue
            matches=db.execute("""SELECT DISTINCT secfilings, CAST(lastpricedate AS VARCHAR)
                 FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
                 AND trim(ticker)=? AND trim(permaticker)=?""",
                 [row["ticker"],next(iter(ids))]).fetchall()
            if {cik_from_sec_url(url) for url,_ in matches}!={old_cik}:
                continue
            if name=="CONECTIV":
                gates["originalPermanentIssuerMatchBeforeTimeGate"]+=1
                gates["originalBuyBeforeMerger"]+=row["entry_date"]<close_date
                gates["originalBuyOnMergerDate"]+=row["entry_date"]==close_date
                gates["originalBuyAfterElectionCalendarDate"]+=row["entry_date"]>"2002-07-30"
                gates["originalExitAfterMerger"]+=row["exit_date"]>close_date
                if not chronology:
                    continue
            if name=="MCI":
                gates["originalExitBeforeSeparateDividendPayment"]+=row["exit_date"]<"2005-10-27"
                gates["originalPermanentIssuerMatchBeforeTimeGate"]+=1
                gates["originalEntryAfterSeparateOctoberDividendPayment"]+=row["entry_date"]>"2005-10-27"
                gates["originalBuyBeforeLegalClosingDate"]+=row["entry_date"]<close_date
                gates["originalExitAfterLegalClosingDate"]+=row["exit_date"]>close_date
                if not chronology:
                    continue
            if name=="METAVANTE":
                gates["originalPermanentIssuerMatchBeforeTimeGate"]+=1
                gates["entrySameDayAsEffective"]+=row["entry_date"]==close_date
                gates["entryAfterEffectiveDate"]+=row["entry_date"]>close_date
                gates["exitBeforeEffectiveDate"]+=row["exit_date"]<close_date
                gates["exitSameDayAsEffective"]+=row["exit_date"]==close_date
                if not chronology:
                    continue
            gates["matchedOriginalIssuerAndMonth"]+=1
            lasts={last for _,last in matches}
            if name=="METAVANTE":
                gates["effectiveTimeBeforeSameDayExitClose"]+=row["exit_date"]==close_date
                gates["lastArchivedQuoteBeforeEffectiveDay"]+=lasts=={"2009-09-30"}
                gates["singleGapMonth"]+=month_counts[row["month"]]==1
            if name=="IPALCO":
                gates["terminalDateMatchesIssuer"]+=lasts=={close_date}
            if name=="ATH":
                gates["terminalDateMatchesIssuer"]+=lasts=={"2021-12-31"}
            if name=="EXPE_2003":
                gates["terminalDateMatchesIssuer"]+=lasts=={close_date}
            entry_quote=raw_quote_value(row["ticker"],row["entry_date"])
            gates["verifiedPredecessorRawEntry"]+=entry_quote is not None
            events=db.execute("""SELECT lower(trim(action)),try_cast(value AS DOUBLE) FROM actions
                WHERE trim(ticker)=? AND try_cast(date AS DATE)>? AND try_cast(date AS DATE)<=?""",
                [row["ticker"],row["entry_date"],row["exit_date"]]).fetchall()
            gates["matchingAcquisitionRatio"]+=sum(code=="acquisitionstock" and value is not None and
                math.isclose(value,ratio,rel_tol=0,abs_tol=.00001) for code,value in events)
            gates["predecessorOtherEconomicEvents"]+=sum(code not in {"acquisitionstock","delisted",
                "acquisitionby","mergerto","tickerchangefrom","tickerchangeto"} for code,_ in events)
            successors=db.execute("""SELECT DISTINCT trim(permaticker), secfilings FROM tickers
                WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)=?
                AND try_cast(firstpricedate AS DATE)<=try_cast(? AS DATE)
                AND try_cast(lastpricedate AS DATE)>=try_cast(? AS DATE)""",
                [new_ticker,row["exit_date"],row["exit_date"]]).fetchall()
            if name=="EXPE_2003":
                # Disclosure says common share, not merely same issuer. Look
                # for different archive alias and require permanent identity,
                # dated availability, issuer, the acquisition's reciprocal
                # event, and same unadjusted quote if aliases both resolve.
                known={"IACI","USAI","IAC","IAC1","IACI1","IACI2","MTCH"}
                candidate_rows=db.execute("""SELECT DISTINCT trim(ticker),trim(permaticker),secfilings,
                       CAST(try_cast(firstpricedate AS DATE) AS VARCHAR),CAST(try_cast(lastpricedate AS DATE) AS VARCHAR)
                       FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
                       AND (secfilings LIKE '%891103%' OR upper(trim(ticker)) IN ('IACI','USAI','IAC','IAC1','IACI1','IACI2','MTCH'))""").fetchall()
                alias_candidates=[(sym,ident) for sym,ident,url,lo,hi in candidate_rows if sym and ident and lo and hi
                            and lo<=close_date<=row["exit_date"]<=hi and cik_from_sec_url(url)==new_cik]
                matches=sorted(set(alias_candidates))
                gates["sameCikDatedSymbols"]=len({sym for sym,ident in matches})
                gates["sameCikDatedPermanentIdentities"]=len({ident for sym,ident in matches})
                gates["publicAliasMetadataRows"]=sum(sym in known for sym,_,_,_,_ in candidate_rows)
                verified={}
                for symbol,ident in matches:
                    px=raw_quote_value(symbol,row["exit_date"])
                    if px is None:
                        continue
                    gates["rawExitAmongDatedSameCikAliases"]+=1
                    both=db.execute("""SELECT count(*) FROM actions WHERE trim(ticker)=?
                       AND lower(trim(action))='acquisitionof'
                       AND abs(date_diff('day',try_cast(date AS DATE),try_cast(? AS DATE)))<=2""",
                       [symbol,close_date]).fetchone()[0]
                    if both==1:
                        verified[(symbol,ident)]=px
                gates["sameCikQuoteAndOneAcquisitionOfNearby"]=len(verified)
                gates["uniqueReciprocalArchiveIdentity"]=len({i for _,i in verified})==1 and len(set(verified.values()))==1
                # Literal IACI meta gate remains unchanged below. A same-CIK
                # alternate alone does not prove the common class or fraction cash.
            if {cik_from_sec_url(u) for i,u in successors}!={new_cik} or len({i for i,u in successors})!=1:
                gates["successorMetadataNotUnique"]+=1
                continue
            exit_quote=raw_quote_value(new_ticker,row["exit_date"])
            gates["verifiedSuccessorRawScheduledExit"]+=exit_quote is not None
            succ_actions=db.execute("""SELECT lower(trim(action)) FROM actions
                 WHERE trim(ticker)=? AND try_cast(date AS DATE)>=? AND try_cast(date AS DATE)<=?""",
                 [new_ticker,close_date,row["exit_date"]]).fetchall()
            gates["successorWindowActionRows"]+=len(succ_actions)
            for typ, in succ_actions:
                gates["successorAction_"+typ]+=1
            if name=="METAVANTE":
                expected=("2009-09-24","2009-09-25","2009-09-28","2009-09-29","2009-09-30")
                gates["allFiveContractFractionPriceInputsPresent"]+=all(raw_quote_value(new_ticker,d) is not None for d in expected)
            if name=="IPALCO":
                p=db.execute("""SELECT try_cast(date AS DATE),try_cast(closeunadj AS DOUBLE)
                   FROM stocks WHERE trim(ticker)=? AND try_cast(date AS DATE) BETWEEN
                         try_cast(? AS DATE)-INTERVAL 60 DAY AND try_cast(? AS DATE)-INTERVAL 1 DAY
                   ORDER BY try_cast(date AS DATE) DESC LIMIT 25""",
                   [new_ticker,close_date,close_date]).fetchall()
                # Exactly 25 consecutive exchange weekdays from 20 Feb to
                # 26 Mar 2001 inclusive; Presidents' Day was 19 Feb.
                end_date=dt.date.fromisoformat(close_date)
                expected=sorted((end_date-dt.timedelta(days=n) for n in range(1,36)
                                if (end_date-dt.timedelta(days=n)).weekday()<5),reverse=True)[:25]
                complete=[d for d,v in p]==expected and all(v is not None and math.isfinite(v) and v>0 for _,v in p)
                gates["cashInLieuPriceInputsPresent"]+=complete
                if complete and entry_quote and exit_quote and gates["matchingAcquisitionRatio"]==1 and gates["predecessorOtherEconomicEvents"]==0 and all(t=="acquisitionof" for t, in succ_actions):
                    average=sum(v for _,v in p[5:25])/20
                    fraction_model[name]=fraction_cash_sensitivity(entry_quote,exit_quote,average)
                    # Agreement annex: $25 divided by the specified average,
                    # subject to a $31.50 minimum denominator. This verifies the
                    # pricing window independently, not any actual lot.
                    implied=25/max(average,31.50)
                    ipalco_receipt={
                        "windowReproducesPublishedRatioAtThreeDecimals":abs(implied-ratio)<.0005,
                        "singleGapMonth":month_counts[row["month"]]==1,
                        "successorQuoteExistsAtOriginalExit":True,
                        "wholeShareInterestAndCashInLieuLegallyAriseAtEffectiveTime":True,
                        "physicalCertificateProcessRequiresSurrender":True,
                        "brokerCreditOrOriginalLotVerified":False,
                        "eligibleForStrictPromotion":False,
                        "sources":[
                            "https://www.sec.gov/Archives/edgar/data/874761/000091205700039913/s-4-a.txt",
                            "https://www.sec.gov/Archives/edgar/data/728391/000095010302000333/apr0202_s4.txt"
                        ],
                    }
        share_gate[name]=dict(gates)
    report["metavanteClosingEvidence"]={"effectiveEastern":"2009-10-01T10:00:00-04:00",
        "successorSharesPerShare":1.35,"fractionUsesFivePriorSessionCloses":True,
        "formalRepair":False,
        "sources":["https://www.sec.gov/Archives/edgar/data/1399768/000119312509210989/ds8pos.htm",
                   "https://www.sec.gov/Archives/edgar/data/1136893/000095012309014369/g18646a1sv4za.htm"]}
    report["ipalcoSettlementTimingAudit"]=ipalco_receipt
    # Separate realized aggregate cash-flow evidence from exact per-share receipt.
    # The June statement is common only; the audited split-period line combines
    # common and preferred, so an apparent tie is corroboration, not attribution.
    keyspan_june_shares=175_936_537
    keyspan_aug1_est=keyspan_june_shares*.475/1e6
    keyspan_stub_est=keyspan_june_shares*.237/1e6
    assert round(keyspan_aug1_est,1)==round(250.4-166.8,1)==83.6
    assert round(keyspan_stub_est,1)==41.7
    report["keyspanDividendPaymentBridge"]={
        "commonPaidThroughJuneM":166.8,"combinedPaidThroughClosingM":250.4,
        "combinedPaidSuccessorThroughMar2008M":41.7,
        "regularDivUsingJulyRecordDateShareCountM":round(keyspan_aug1_est,3),
        "stubDivUsingJulyShareCountProxyM":round(keyspan_stub_est,3),
        "numericalTieIsNotExactAttribution":True,
        "stubPayDateOrMonthlyCashAvailableUnverified":True,
        "sources":["https://www.sec.gov/Archives/edgar/data/1062379/000106237907000029/ks10q-june2007.txt",
                   "https://www.nationalgrid.com/sites/default/files/documents/ngy08-keyspancorpmarch2008.pdf#page=6",
                   "https://www.sec.gov/Archives/edgar/data/1062379/000106237907000027/ex991-8kaug307.txt"],
        "formalRepair":False}
    # Two separate events from the SEC, not a single exchange:
    # Oct 25 ex-distribution: 1.047732 FNT; Nov 9 final merger: 0.537410 FIS.
    # The close Form 8-K overrides the preliminary 0.537228 figure, not vendor data.
    # Value only the legs the actual archived holding date entitles.
    # Fractional cash (sell-agent proceeds) remains unresolved, not a close.
    fnf=Counter()
    for row in anomalies:
        if not row["entry_present"] or row["exit_present"]:
            continue
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1:
            continue
        expiry=db.execute("""SELECT DISTINCT secfilings,CAST(lastpricedate AS VARCHAR)
              FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
              AND trim(ticker)=? AND trim(permaticker)=?""",
              [row["ticker"],next(iter(ids))]).fetchall()
        if {cik_from_sec_url(u) for u,_ in expiry}!={"0000809398"}:
            continue
        e,x=row["entry_date"],row["exit_date"]
        fnf["matchedOriginalIssuer"]+=1
        fnf["singleGapMonth"]+=month_counts[row["month"]]==1
        fnf["verifiedRawOldEntry"]+=raw_quote_value(row["ticker"],e) is not None
        fnf["eligibilityWindowCrossesFntExDate"]+=e<"2006-10-25"<=x
        fnf["holdingWindowCrossesFisMerger"]+=e<"2006-11-09"<=x
        acts=db.execute("""SELECT lower(trim(action)),try_cast(value AS DOUBLE),CAST(try_cast(date AS DATE) AS VARCHAR)
              FROM actions WHERE trim(ticker)=? AND try_cast(date AS DATE)>? AND try_cast(date AS DATE)<=?""",
              [row["ticker"],e,x]).fetchall()
        fnf["eventTagsInWindow"]+=len(acts)
        for typ,value,day in acts:
            if typ in {"spinoff","acquisitionstock","acquisitionby","delisted","dividend","tickerchangeto","tickerchangefrom"}:
                fnf["action_"+typ]+=1
            if value is not None and abs(value-1.047732)<.00001:
                fnf["archiveMatchingFntRatio"]+=1
            if typ=="acquisitionstock" and value is not None:
                if math.isclose(value,.537228,rel_tol=0,abs_tol=.00001):
                    fnf["archiveMatchingFisPreliminaryRatio"]+=1
                elif math.isclose(value,.537410,rel_tol=0,abs_tol=.00001):
                    fnf["archiveMatchingFisFinalRatio"]+=1
                else:
                    fnf["archiveFisRatioOutsideVerifiedTerms"]+=1
        def quote_for_cik(cik, preferred):
            # Query known contemporaneous aliases, then require CIK and
            # permanent identity to be valid at that day's scheduled exit.
            for sym in preferred:
                meta=db.execute("""SELECT DISTINCT trim(permaticker),secfilings FROM tickers
                    WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)=?
                    AND try_cast(firstpricedate AS DATE)<=try_cast(? AS DATE)
                    AND try_cast(lastpricedate AS DATE)>=try_cast(? AS DATE)""",[sym,x,x]).fetchall()
                if len({i for i,_ in meta})==1 and {cik_from_sec_url(u) for _,u in meta}=={cik}:
                    if raw_quote_value(sym,x) is not None:
                        return True
            return False
        if e<"2006-10-25"<=x:
            fnf["fntLegRawQuoteVerified"]+=quote_for_cik("0001331875",("FNT","FNF"))
        if e<"2006-11-09"<=x:
            fnf["fisLegRawQuoteVerified"]+=quote_for_cik("0001136893",("FIS",))
        else:
            fnf["remainingOldFNFQuoteVerified"]+=quote_for_cik("0000809398",(row["ticker"],"FNF"))
    report["oldFNFTwoDistinctEventAudit"]={**dict(fnf),
        "finalCloseFISRatioFrom8K":.537410,"preliminaryFISRatio":.537228,
        "ratioInPreliminaryAnnouncementIsNotFinal":True,
        "reportedClosingTerms":"https://www.sec.gov/Archives/edgar/data/1136893/000089256906001351/a25044e8vk.htm",
        "fractionPaidByAgentFromNetSaleProceeds":True,"actualFractionProceedsVerified":False}
    report["stockTransferAdditionalPublicTerms"]=[
        "https://www.sec.gov/Archives/edgar/data/891103/000104746903023703/a2112830zs-4a.htm",
        "https://www.sec.gov/Archives/edgar/data/891103/000104746903037550/a2122483z10-q.htm",
        "https://www.sec.gov/Archives/edgar/data/1331875/000089256906001258/a21748a2sv1za.htm",
        "https://www.sec.gov/Archives/edgar/data/809398/000089256906001307/a24552exv99w1.htm",
    ]
    report["shareConversionArchiveGates"]=share_gate
    report["shareConversionIsFormalRepair"]=False
    report["fractionCashSensitivity"]=fraction_model
    db.close()

    user_agent = os.environ.get("SEC_USER_AGENT") or "StockPoolResearch huashihao94-ux@users.noreply.github.com"
    cache = {}
    def load(filename):
        if filename not in cache:
            if not re.fullmatch(r"CIK\d{10}(?:-submissions-\d+)?\.json", filename):
                raise ValueError("unexpected SEC submissions path")
            time.sleep(.35)
            req = Request("https://data.sec.gov/submissions/" + filename,
                          headers={"User-Agent":user_agent, "Accept":"application/json"})
            with urlopen(req, timeout=12) as res:
                cache[filename] = json.load(res)
        return cache[filename]

    # Aggregate triage; do not expose selected symbols or vendor rows.
    frequencies=Counter(month_counts.values())
    report["unresolvedMonthsByRemainingTradeCount"]={str(n):v for n,v in sorted(frequencies.items())}
    report["fullyUnlockableWithOneRepair"] = frequencies.get(1,0)
    public_links = []
    for _,event,cik in ([] if "--offline" in sys.argv else sorted(candidates, reverse=True)[:12]):
        try:
            filings = load(f"CIK{cik}.json")["filings"]
            matches = closing_filings(cik,event,filings["recent"])
            for prior in filings.get("files", []):
                lo,hi=(dt.date.fromisoformat(prior[k]) for k in ("filingFrom","filingTo"))
                if lo <= event + dt.timedelta(days=8) and hi >= event:
                    matches.extend(closing_filings(cik,event,load(prior["name"])))
            if matches:
                public_links.append(min(matches)[1])
            if len(set(public_links)) >= 4:
                break
        except Exception as exc:
            error = f'HTTP {exc.code}' if isinstance(exc, HTTPError) else type(exc).__name__
            report['secErrorCounts'][error] = report['secErrorCounts'].get(error,0) + 1
            report['secLookupUnavailable'] += 1
            if isinstance(exc, HTTPError) and exc.code in (403, 429):
                break
    if not public_links and candidates:
        # Preserve an official public issuer directory link only, not dates,
        # archive prices, vendor-specific identifiers or the private shortlist.
        prioritized = dict.fromkeys(cik for _,_,cik in sorted(candidates,reverse=True))
        report['publicIssuerLookup'] = [f'https://data.sec.gov/submissions/CIK{cik}.json'
                                        for cik in list(prioritized)[:3]]
    report["filingCandidates"] = list(dict.fromkeys(public_links))[:4]
    report["cashLeadsWithUnambiguousCik"] = len(candidates)
    report["singleGapCashLeads"] = sum(single for single,_,_ in candidates)
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]))
