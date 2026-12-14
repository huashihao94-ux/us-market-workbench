"""Select public SEC closing-filing links for manual review of private replay leads."""
import datetime as dt
from collections import Counter
import json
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

def main(root):
    restore(root / "replay.enc", root / "replay.json")
    snapshot = json.loads((root / "replay.json").read_text())
    anomalies = snapshot["anomalyRecords"]
    settled = snapshot.get("verifiedCashCases", [])
    unresolved = {(row["ticker"], row["month"]) for row in anomalies}
    verified = {(row["ticker"], row["month"]) for row in settled}
    if (len(unresolved) != len(anomalies) or len(verified) != len(settled)
            or unresolved & verified or len(unresolved) + len(verified) != 64):
        raise ValueError("unexpected baseline anomaly reconciliation")
    report = {"originalCases": 64, "remainingCases": len(anomalies), "filingCandidates": [], "secLookupUnavailable":0, "secErrorCounts":{},
              "publicIssuerLookup":None,
              "note": "Public SEC filings to review. No payout or case is certified by this scan."}
    db = duckdb.connect()
    attach(db, root, "tickers")
    candidates = set()
    month_counts = Counter(row['month'] for row in anomalies)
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
        meta = db.execute("""SELECT DISTINCT secfilings FROM tickers
                WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)=?
                AND trim(permaticker)=? AND lastpricedate=?""",
                [row["ticker"], next(iter(identities)), next(iter(dates))]).fetchall()
        ciks = {cik_from_sec_url(url) for url, in meta}
        if len(ciks) == 1 and None not in ciks:
            cik = next(iter(ciks))
            if cik not in PROVEN_CIKS and cik not in REVIEWED_SEPARATELY:
                event = dt.date.fromisoformat(next(iter(dates)))
                candidates.add((month_counts[row["month"]]==1, event, cik))
    # Exact dates and class identity only; public directory links do not
    # certify that an entry really traded. Keep private symbols out of logs.
    missing_buy_ciks=set()
    buy_gate_counts=Counter()
    for row in anomalies:
        if row["entry_present"]:
            continue
        identities={str(v.get("permaticker") or "").strip() for v in row["identities"]}-{""}
        if len(identities)!=1:
            buy_gate_counts["non_unique_identity"]+=1
            continue
        found=db.execute("""SELECT DISTINCT secfilings FROM tickers
            WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(permaticker)=?
            AND trim(ticker)=?""",[next(iter(identities)),row["ticker"]]).fetchall()
        ciks={cik_from_sec_url(url) for url, in found}
        if len(ciks)!=1 or None in ciks:
            buy_gate_counts["no_unique_public_cik"]+=1
            continue
        cik=next(iter(ciks))
        if cik in {"0000909109","0000350563","0000102741"}:
            buy_gate_counts["previously_reviewed_termination_issuer"]+=1
            continue
        buy_gate_counts["unique_public_cik_remaining"]+=1
        missing_buy_ciks.add(cik)
    report["missingEntryPublicDirectory"]=[f"https://data.sec.gov/submissions/CIK{cik}.json"
                                          for cik in sorted(missing_buy_ciks)]
    report["missingEntryIdentityEvidenceCounts"]=dict(buy_gate_counts)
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
    for case in anomalies:
        if not re.fullmatch(r"KSE[0-9]*",case["ticker"]):
            continue
        gate=Counter()
        for item in case.get("actionLeads",[]):
            typ=item.get("action","")
            if typ=="acquisitioncash": gate["cashEventSeen"]+=1
            if typ=="dividend": gate["dividendEventSeen"]+=1
            if typ=="dividend" and item.get("date") in {"2007-08-20","2007-08-21","2007-08-22","2007-08-23","2007-08-24"}:
                gate["terminalWindowDividendSeen"]+=1
        report["knownPublicKeyspanEvidence"] = dict(gate)
    public_links = []
    for _,event,cik in sorted(candidates, reverse=True)[:12]:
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
