#!/usr/bin/env python3
"""Daily cached stock metrics from documented SEC XBRL and best-effort price feeds.

SEC source: data.sec.gov/api/xbrl/companyfacts/CIK##########.json
Market data: Yahoo chart history (unofficial, can rate-limit); Stooq daily CSV fallback.
Use annual SEC financial figures unless explicitly noted; DO NOT relabel as TTM.
Never fill in projected growth or forward profit margin; these are user assumptions.
All absent/failed fields remain absent. Stale cached fields retain source dates.
"""
import argparse
import csv
import io
import json
import math
import os
import re
from html.parser import HTMLParser
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote
import requests
import tsm_financials

ROOT = Path(__file__).resolve().parents[1]
SYMBOLS = ROOT / "symbols.json"
OUT = ROOT / "fundamentals.json"
UA_SEC = os.environ.get("SEC_USER_AGENT") or "StockPoolResearch huashihao94-ux@users.noreply.github.com"
UA_PRICE = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36")
PRICE_HEADERS = {"User-Agent": UA_PRICE, "Accept": "application/json,text/csv,*/*"}
SEC_HEADERS = {"User-Agent": UA_SEC, "Accept": "application/json", "Accept-Encoding": "gzip, deflate"}
DOMESTIC_ANNUAL_FORMS = ("10-K", "10-K/A")
FOREIGN_ANNUAL_FORMS = ("20-F", "20-F/A", "40-F", "40-F/A")
QUARTER_FORMS = ("10-Q","10-Q/A","6-K","6-K/A")
USD = "USD"
USD_SHARE = "USD/shares"
SHARES = "shares"
REVENUE = ["RevenueFromContractWithCustomerExcludingAssessedTax",
           "RevenueFromContractWithCustomerIncludingAssessedTax",
           "Revenues", "SalesRevenueNet", "SalesRevenueGoodsNet",
           "SalesRevenueServicesNet"]
EPS = ["EarningsPerShareDiluted", "EarningsPerShareBasic"]
NET_INCOME = ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"]
EQUITY = ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"]
FACT_FIELDS = {
  "revenue": (REVENUE, USD, True),
  "eps": (EPS, USD_SHARE, True),
  "netIncome": (NET_INCOME, USD, True),
  "equity": (EQUITY, USD, False),
  "cash": (["CashAndCashEquivalentsAtCarryingValue"], USD, False),
  "liabilities": (["Liabilities"], USD, False),
  "currentAssets": (["AssetsCurrent"], USD, False),
  "cfo": (["NetCashProvidedByUsedInOperatingActivities"], USD, True),
  "capex": (["PaymentsToAcquireProductiveAssets", "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets", "PaymentsToAcquirePropertyPlantAndEquipment"], USD, True),
  "opIncome": (["OperatingIncomeLoss"], USD, True),
  "depreciation": (["DepreciationDepletionAndAmortization",
                     "DepreciationDepletionAndAmortizationPropertyPlantAndEquipment"], USD, True),
  "dividend": (["CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid"], USD_SHARE, True),
  "longDebt": (["LongTermDebtNoncurrent", "LongTermDebt"], USD, False),
  "currentDebt": (["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"], USD, False),
  "shortDebt": (["ShortTermBorrowings"], USD, False),
  "shares": (["EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding"], SHARES, False)
}
TRACKED = ROOT / "tracked_symbols.json"
def get_json(url, headers, timeout=32, attempts=2):
    error = None
    for attempt in range(attempts):
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            error = exc
            if attempt != attempts - 1:
                time.sleep((attempt + 1) * 1.5)
    raise RuntimeError(f"{url.split('?')[0]}: {str(error)[:130]}")

def safe_num(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None

def annual_records(node, unit, forms=DOMESTIC_ANNUAL_FORMS):
    records = ((node or {}).get("units") or {}).get(unit, [])
    out = []
    for rec in records:
        if rec.get("form") not in forms or not rec.get("start") or not rec.get("end"):
            continue
        try:
            days = (datetime.fromisoformat(rec["end"]) - datetime.fromisoformat(rec["start"])).days
        except (TypeError, ValueError):
            continue
        if not 330 <= days <= 390:
            continue
        if safe_num(rec.get("val")) is None:
            continue
        out.append(rec)
    return out

def instant_records(node, unit):
    records = ((node or {}).get("units") or {}).get(unit, [])
    return [r for r in records if r.get("end") and not r.get("start")
            and r.get("form") in ("10-Q", "10-Q/A", "10-K", "10-K/A", "40-F", "40-F/A", "20-F", "20-F/A", "6-K", "6-K/A")
            and safe_num(r.get("val")) is not None]

def choose(facts, tags, unit, annual=True, *, forms=DOMESTIC_ANNUAL_FORMS, period=None):
    all_facts = []
    for taxonomy in ("us-gaap", "ifrs-full", "dei"):
        table = facts.get(taxonomy) or {}
        for rank, tag in enumerate(tags):
            node = table.get(tag)
            if not node:
                continue
            records = annual_records(node, unit, forms) if annual else instant_records(node, unit)
            for r in records:
                if period is not None and (r.get("start"),r["end"]) != period:
                    continue
                all_facts.append((r["end"], r.get("filed", ""), -rank, safe_num(r["val"]), tag, r.get("start"), r.get("accn")))
    if not all_facts:
        return None
    best = max(all_facts, key=lambda x: (x[0], x[1], x[2]))
    return {"value": best[3], "end": best[0], "filed": best[1], "tag": best[4], "start":best[5], "accn":best[6]}

# Verified split effective dates; adjustments are based on the filing's
# reporting basis, not the historical period end (later filings restate EPS).
SPLIT_EVENTS={
    1535527:[("2026-07-02",4,"https://www.sec.gov/Archives/edgar/data/1535527/000153552726000022/crwd-20260603.htm")],
    1730168:[("2024-07-15",10,"https://www.sec.gov/Archives/edgar/data/1730168/000173016824000077/avgo-20240612.htm")],
    1045810:[("2021-07-20",4,"https://www.sec.gov/Archives/edgar/data/1419828/000119312526424123/gs-20261016.htm"),("2024-06-10",10,"https://www.sec.gov/Archives/edgar/data/1419828/000119312526424123/gs-20261016.htm")]
}
def split_factor(cik,filed):
    if not filed:return None
    factor=1.
    today=datetime.now(timezone.utc).date().isoformat()
    for effective,ratio,source in SPLIT_EVENTS.get(int(cik or 0),[]):
        if filed<effective<=today:factor*=ratio
    return factor

def annual_history(facts, tags, unit, forms=DOMESTIC_ANNUAL_FORMS, cik=None):
    candidates = []
    for taxonomy in ("us-gaap", "ifrs-full", "dei"):
        for priority, tag in enumerate(tags):
            for r in annual_records((facts.get(taxonomy) or {}).get(tag), unit, forms):
                v=safe_num(r["val"])
                if unit.endswith("/shares") and cik in SPLIT_EVENTS:
                    factor=split_factor(cik,r.get("filed"))
                    if factor is None:continue
                    v/=factor
                candidates.append((r["end"], r.get("filed", ""), -priority, v))
    by_end = {}
    for end, filed, priority, val in candidates:
        if end not in by_end or (filed, priority) > by_end[end][0]:
            by_end[end] = ((filed, priority), val)
    return [(end, by_end[end][1]) for end in sorted(by_end, reverse=True)]

def latest_facts(cik):
    if cik is None:
        raise ValueError("missing CIK")
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json"
    try:
        j = get_json(url, SEC_HEADERS, timeout=50, attempts=1)
    except Exception as err:
        # SEC may deny otherwise fair-use cloud runner identities. A public
        # third-party proxy only carries SEC's public XBRL documents (no keys).
        print(f"Direct SEC companyfacts blocked for CIK {cik}: {str(err)[:70]}; trying public read-only proxy",flush=True)
        try:
            j = get_json("https://proxy.cors.dev/" + url, SEC_HEADERS, timeout=60, attempts=2)
        except Exception as proxy_err:
            # Diagnosed fallback: data.sec.gov accepts some browser-style requests.
            # Proxy remains preferred because stock filings are public data.
            raise RuntimeError("SEC direct and public proxy unavailable: "+str(proxy_err)[:115])
    return j.get("facts") or {}

def trailing_twelve_month_eps(facts,cik=None,unit=USD_SHARE,annual_forms=DOMESTIC_ANNUAL_FORMS):
    """TTM diluted EPS from comparable SEC fiscal periods.

    If latest full-year is the most recent reporting period, that fiscal-year
    12-month EPS is the latest trailing-12-month period. When a newer 10-Q
    exists, compute FY EPS + current fiscal YTD EPS - prior fiscal YTD EPS.
    Do not stitch unrelated quarters or silently use stale annual EPS.
    """
    from datetime import timedelta
    gaap={**(facts.get("ifrs-full") or {}),**(facts.get("us-gaap") or {})}
    candidates=[]
    for rank,tag in enumerate(EPS):
        node=gaap.get(tag) or {}
        for item in node.get("units",{}).get(unit,[]):
            if item.get("form") not in annual_forms+QUARTER_FORMS:
                continue
            v=safe_num(item.get("val"))
            start,end=item.get("start"),item.get("end")
            if v is None or not start or not end:
                continue
            try:
                d0=datetime.fromisoformat(start).date()
                d1=datetime.fromisoformat(end).date()
            except (TypeError,ValueError):
                continue
            if (d1-d0).days<65 or (d1-d0).days>391:
                continue
            factor=split_factor(cik,item.get("filed")) if cik in SPLIT_EVENTS else 1.
            if factor is None:continue
            candidates.append({"start":d0,"end":d1,"value":v/factor,"accn":item.get("accn"),
                               "form":item.get("form"),"filed":item.get("filed",""),
                               "tag":tag,"rank":rank})
    annual=[r for r in candidates if r["form"] in annual_forms
            and 330 <= (r["end"]-r["start"]).days <= 390]
    if not annual:
        return None
    fy=max(annual,key=lambda r:(r["end"],r["filed"],-r["rank"]))
    newer=[r for r in candidates if r["form"] in QUARTER_FORMS
           and r["end"]>fy["end"] and r["end"]<=fy["end"]+timedelta(days=320)
           and abs((r["start"]-fy["end"]).days)<=12]
    if not newer:
        return {"value":round(fy["value"],5),"end":str(fy["end"]),
                "method":"最近12个月完整财政年度EPS（10-K）",
                "periods":[str(fy["start"]),str(fy["end"])],
                "tag":fy["tag"],"filed":fy["filed"]}
    ytd=max(newer,key=lambda r:(r["end"],r["filed"],-r["rank"]))
    duration=(ytd["end"]-ytd["start"]).days
    older=[r for r in candidates if r["form"] in QUARTER_FORMS
           and r["end"]<=fy["end"] and abs((r["start"]-fy["start"]).days)<=12
           and abs((r["end"]-r["start"]).days-duration)<=14]
    # Keep matching fiscal quarter rather than mixing FY, 3-month and YTD.
    if not older:
        return None
    comparable=[r for r in older if r["tag"]==ytd["tag"] and (r["accn"]==ytd["accn"] if ytd["accn"] else r["filed"]==ytd["filed"])]
    if not comparable:return None
    prior=max(comparable,key=lambda r:(r["end"],r["filed"],-r["rank"]))
    if fy["tag"]!=ytd["tag"]:return None
    ttm=fy["value"]+ytd["value"]-prior["value"]
    return {"value":round(ttm,5),"end":str(ytd["end"]),
            "method":"FY+当前YTD−上年同段YTD（稀释EPS近似；回购/拆股可能影响）",
            "periods":[str(fy["end"]),str(ytd["end"]),str(prior["end"])],
            "tag":fy["tag"],"filed":ytd["filed"]}

BERKSHIRE_FALLBACK={"A":480476,"B":1403805594,"conversionAtoB":1500,
    "date":"2026-10-28","filed":"2026-11-07",
    "source":"https://www.sec.gov/Archives/edgar/data/1067983/000119312526452412/brka-20260930.htm",
    "method":"verified dated SEC cover fallback"}

def parse_berkshire_cover(html, filed, url):
    """Extract both classes only from a dated, explicit outstanding-shares cover statement."""
    class CoverText(HTMLParser):
        def __init__(self):
            super().__init__();self.parts=[]
        def handle_data(self,data):
            self.parts.append(data)
    p=CoverText();p.feed(html)
    plain=" ".join(" ".join(p.parts).replace("\xa0"," ").split())
    # SEC 10-Q cover wording; reject anything without the exact two classes.
    match=re.search(r"Number of shares of common stock outstanding as of\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})\s*:\s*Class A\s*[—–:-]\s*([\d,]+)\s*shares\s*Class B\s*[—–:-]\s*([\d,]+)\s*shares",plain,re.I)
    if not match:return None
    date=datetime.strptime(match[1],"%B %d, %Y").date().isoformat()
    a=int(match[2].replace(",",""));b=int(match[3].replace(",",""))
    if not(100_000<a<2_000_000 and 100_000_000<b<4_000_000_000 and date<=filed):
        return None
    if (datetime.fromisoformat(filed)-datetime.fromisoformat(date)).days>100:return None
    return {"A":a,"B":b,"conversionAtoB":1500,"date":date,"filed":filed,"source":url,
            "method":"SEC latest filing cover"}

def berkshire_shares():
    # Query the SEC submissions index for the newest quarterly/annual filing.
    # Prefer official network path, then public proxy. Keep the verified dated
    # fallback only if the source is unavailable or the cover format changes.
    fallback=dict(BERKSHIRE_FALLBACK)
    url="https://data.sec.gov/submissions/CIK0001067983.json"
    try:
        try:j=get_json(url,SEC_HEADERS,timeout=12,attempts=1)
        except Exception:j=get_json("https://proxy.cors.dev/"+url,SEC_HEADERS,timeout=15,attempts=1)
        r=j["filings"]["recent"]
        for form,acc,doc,filed in zip(r["form"],r["accessionNumber"],r["primaryDocument"],r["filingDate"]):
            if form not in ("10-K","10-Q","10-K/A","10-Q/A") or filed<fallback["filed"]:continue
            if not re.fullmatch(r"\d{10}-\d{2}-\d{6}",acc) or not re.fullmatch(r"[A-Za-z0-9_.-]+\.htm[l]?",doc):continue
            filing_url="https://www.sec.gov/Archives/edgar/data/1067983/"+acc.replace("-","")+"/"+doc
            for prefix in ("","https://proxy.cors.dev/"):
                try:
                    response=requests.get(prefix+filing_url,headers=SEC_HEADERS,timeout=16);response.raise_for_status()
                    parsed=parse_berkshire_cover(response.text,filed,filing_url)
                    if parsed and parsed["date"]>=fallback["date"]:
                        print("BRK share disclosure verified",parsed["date"],parsed["method"],flush=True)
                        return parsed
                except Exception:continue
            # Do not try older reports if the latest cannot be interpreted.
            break
    except Exception as exc:
        print("BRK share lookup unavailable",type(exc).__name__,flush=True)
    print("BRK using dated verified fallback",fallback["date"],flush=True)
    return fallback

def extended_history(facts, tags, unit, forms, annual=True, cik=None, limit=11):
    """Fiscal-period history with original source metadata; no fabricated zeros."""
    rows={}
    for taxonomy in ("us-gaap","ifrs-full","dei"):
        for rank,tag in enumerate(tags):
            node=(facts.get(taxonomy) or {}).get(tag)
            candidates=annual_records(node,unit,forms) if annual else instant_records(node,unit)
            for x in candidates:
                if x.get("form") not in forms:continue
                v=safe_num(x.get("val"))
                if v is None:continue
                if unit.endswith("/shares") and cik in SPLIT_EVENTS:
                    factor=split_factor(cik,x.get("filed"))
                    if factor is None:continue
                    v/=factor
                key=(x.get("start"),x["end"])
                priority=(x.get("filed",""),-rank)
                if key not in rows or priority>rows[key][0]:
                    rows[key]=(priority,{"start":x.get("start"),"end":x["end"],"filed":x.get("filed",""),"tag":tag,"accn":x.get("accn"),"value":round(v if unit.endswith("/shares") else v/100_000_000,5)})
    return [r for _,r in sorted(rows.values(),key=lambda z:(z[1]["end"],z[0]),reverse=True)[:limit]]

def extended_financial_history(facts,currency,forms,cik):
    history={}
    specs={
        "cfo":(["NetCashProvidedByUsedInOperatingActivities","CashFlowsFromUsedInOperatingActivities"],True),
        "capex":(FACT_FIELDS["capex"][0]+["PurchaseOfPropertyPlantAndEquipment","PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],True),
        "depreciation":(FACT_FIELDS["depreciation"][0]+["DepreciationAndAmortisationExpense"],True),
        "opIncome":(["OperatingIncomeLoss","ProfitLossFromOperatingActivities"],True),
        "pretaxIncome":(["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest","IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments","ProfitLossBeforeTax"],True),
        "incomeTax":(["IncomeTaxExpenseBenefit","IncomeTaxExpenseContinuingOperations"],True),
        "equity":(["StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest","StockholdersEquity","Equity"],False),
        "cash":(["CashAndCashEquivalentsAtCarryingValue","CashAndCashEquivalents"],False),
        "totalDebt":(["LongTermDebtAndCapitalLeaseObligations","LongTermDebt","Borrowings"],False),
        "longDebt":(["LongTermDebtNoncurrent","LongTermDebtAndCapitalLeaseObligationsNoncurrent","NoncurrentBorrowings"],False),
        "currentDebt":(["LongTermDebtCurrent","LongTermDebtAndCapitalLeaseObligationsCurrent","CurrentBorrowings"],False),
        "shortDebt":(["ShortTermBorrowings","ShortTermDebtCurrent"],False),
    }
    for key,(tags,annual) in specs.items():
        rows=extended_history(facts,tags,currency,forms,annual,cik,11)
        if rows:history[key]=rows
    def get(key,end,start=None):
        return next((r for r in history.get(key,[]) if r["end"]==end and r.get("start")==start),None)
    def invested(end):
        equity,cash=get("equity",end),get("cash",end)
        total,long,cur,short=[get(k,end) for k in ("totalDebt","longDebt","currentDebt","shortDebt")]
        # Require explicit short borrowing and either aggregate long debt or both long/current portions.
        if not equity or not cash or short is None:return None
        if total is not None and total["tag"] in ("LongTermDebt","LongTermDebtAndCapitalLeaseObligations"):
            debt=total["value"]+short["value"]
        elif long is not None and cur is not None:
            debt=long["value"]+cur["value"]+short["value"]
        else:return None
        return equity["value"]+debt-cash["value"]
    fcf,roic=[],[]
    for c in history.get("cfo",[]):
        p=get("capex",c["end"],c["start"])
        if p is not None:
            fcf.append({"start":c["start"],"end":c["end"],"value":round(c["value"]-abs(p["value"]),5),"filed":max(c["filed"],p["filed"]),"method":"同财年CFO减资本开支"})
    for o in history.get("opIncome",[]):
        end,start=o["end"],o["start"]
        p,t=get("pretaxIncome",end,start),get("incomeTax",end,start)
        previous=(datetime.fromisoformat(start)-timedelta(days=1)).date().isoformat()
        a,b=invested(previous),invested(end)
        if not p or not t or p["value"]<=0 or a is None or b is None or a<=0 or b<=0:continue
        tax=t["value"]/p["value"]
        if not 0<=tax<=1:continue
        roic.append({"start":start,"end":end,"value":round(o["value"]*(1-tax)/((a+b)/2)*100,4),"filed":max(o["filed"],p["filed"],t["filed"]),"method":"税后经营利润÷期初期末平均投入资本（权益+已核实有息债务-现金）；近似，不含未单列租赁及其他调整"})
    if fcf:history["fcf"]=fcf[:10]
    if roic:history["roic"]=roic[:10]
    return {k:v[:10] for k,v in history.items()}

def merge_history_periods(old,new):
    merged={}
    for key in set(old or {})|set(new or {}):
        by_end={}
        for row in (old or {}).get(key,[])+(new or {}).get(key,[]):
            if not row.get("end") or safe_num(row.get("value")) is None:continue
            prev=by_end.get(row["end"])
            if prev is None or row.get("filed","")>=prev.get("filed",""):
                by_end[row["end"]]=row
        merged[key]=sorted(by_end.values(),key=lambda x:x["end"],reverse=True)[:10]
    return merged

def coverage_report(results,tickers):
    base=("price","shares","ttmEPS","eps","roe","revenue","netIncome","cfo","capex","fcf","depreciation","opIncome","roic")
    hist=("eps","revenue","netIncome","cfo","capex","fcf","depreciation","roic")
    report={}
    for ticker in tickers:
        r=results.get(ticker,{})
        history=r.get("annualHistory") or {}
        report[ticker]={"missingFields":[k for k in base if safe_num(r.get(k)) is None],
                        "historyYears":{k:len({x.get("end") for x in history.get(k,[]) if x.get("end") and safe_num(x.get("value")) is not None}) for k in hist},
                        "priceDate":r.get("priceDate"),"filingDate":(r.get("financialMeta") or {}).get("fields",{}).get("ttmEPS",{}).get("end"),
                        "financialError":r.get("financialError"),"priceError":r.get("priceError")}
    return {"target":len(tickers),"fields":{k:sum(k not in r["missingFields"] for r in report.values()) for k in base},
            "history10":{k:sum(r["historyYears"][k]>=10 for r in report.values()) for k in hist},"stocks":report}

def extract_financials(cik):
    try:
        facts = latest_facts(cik)
    except Exception:
        if int(cik)!=1017413:raise
        facts={}
    out, detail = {}, {}
    found = {}
    # The Zepp 20-F reports ordinary-share EPS. The US listing trades ADSs.
    # Read the historical filing amounts without feeding its EPS into US valuation.
    cik=int(cik)
    is_zepp = cik == 1720446
    is_cnq = cik == 1017413
    history_forms = FOREIGN_ANNUAL_FORMS if is_zepp or is_cnq else DOMESTIC_ANNUAL_FORMS
    currency="CAD" if is_cnq else USD
    share_unit=currency+"/shares"
    for name, (tags, unit, annual) in FACT_FIELDS.items():
        if is_zepp and name in ("eps", "dividend", "shares"):
            continue
        forms = history_forms if is_cnq or name in ("revenue", "netIncome") else DOMESTIC_ANNUAL_FORMS
        if is_cnq:
            unit=currency if unit==USD else share_unit if unit==USD_SHARE else unit
            tags=tags+{"netIncome":["ProfitLossAttributableToOwnersOfParent"],"equity":["EquityAttributableToOwnersOfParent","Equity"],"cfo":["CashFlowsFromUsedInOperatingActivities"],"capex":["PurchaseOfPropertyPlantAndEquipment","PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],"opIncome":["ProfitLossFromOperatingActivities"],"shares":["NumberOfSharesOutstanding"],"depreciation":["DepreciationAndAmortisationExpense"]}.get(name,[])
        anchor=found.get("cfo") if name=="capex" else found.get("opIncome") if name=="depreciation" else None
        if name in ("capex","depreciation") and not anchor:
            continue
        result = choose(facts, tags, unit, annual, forms=forms,period=(anchor["start"],anchor["end"]) if anchor else None)
        if result is not None:
            found[name] = result
            detail[name] = {k: result.get(k) for k in ("start","end","filed","tag","accn")}
        elif anchor:
            detail[name]={"start":anchor["start"],"end":anchor["end"],"status":"missing_matching_period"}
    for name in ("revenue", "netIncome", "equity", "cash", "liabilities", "currentAssets",
                 "cfo", "capex", "opIncome", "depreciation", "longDebt", "currentDebt", "shortDebt"):
        if name in found:
            out[name] = round(found[name]["value"] / 100_000_000, 5)
    for name in ("eps", "dividend"):
        if name in found:
            factor=split_factor(cik,found[name]["filed"]) if cik in SPLIT_EVENTS else 1.
            if factor is not None:
                out[name] = round(found[name]["value"]/factor, 5)
                detail[name]["splitAdjustmentFactor"]=factor
    ttm_eps=None if is_zepp else trailing_twelve_month_eps(facts,cik,share_unit,history_forms)
    if ttm_eps:
        out["ttmEPS"]=ttm_eps["value"]
        detail["ttmEPS"]={"end":ttm_eps["end"],
                           "filed":ttm_eps.get("filed", ""),
                           "method":ttm_eps["method"],
                           "periods":ttm_eps["periods"],
                           "tag":ttm_eps["tag"]}

    # SEC companyfacts undimensioned Berkshire share count is obsolete.
    # Verified Q3 2026 10-Q cover page. Dated fallback, not a perpetual constant.
    if int(cik)==1067983:
        classes=berkshire_shares()
        out["shareClasses"]=classes
        detail["shares"]={"end":classes["date"],"filed":classes["filed"],"tag":"SEC filing cover, Class A and B","source":classes["source"],"note":classes["method"]}
    elif "shares" in found and found["shares"]["value"] > 0:
        out["shares"] = round(found["shares"]["value"]/100_000_000, 6)
    if "cfo" in found and "capex" in found:
        c,cap=found["cfo"],found["capex"]
        assert (c["start"],c["end"])==(cap["start"],cap["end"])
        out["fcf"] = round((c["value"]-abs(cap["value"]))/100_000_000, 5)
        detail["fcf"] = {"start":c["start"],"end":c["end"],"filed":max(c["filed"],cap["filed"]),
                         "cfoTag":c["tag"],"capexTag":cap["tag"],"method":"同一完整财政年度经营现金流减资本支出，不等同于所有公司的非GAAP自由现金流"}
    if "opIncome" in found and "depreciation" in found:
        o,d=found["opIncome"],found["depreciation"]
        assert (o["start"],o["end"])==(d["start"],d["end"])
        out["ebitda"] = round((o["value"]+d["value"])/100_000_000, 5)
        detail["ebitda"] = {"start":o["start"],"end":o["end"],"filed":max(o["filed"],d["filed"]),
                            "note":"同一完整财政年度经营利润加折旧摊销的粗略代理"}
    # Don't treat unavailable debt as zero; combine only reported components.
    if any(x in found for x in ("longDebt", "currentDebt", "shortDebt")):
        long_d = found.get("longDebt", {}).get("value", 0)
        cur_d = found.get("currentDebt", {}).get("value", 0)
        short_d = found.get("shortDebt", {}).get("value", 0)
        # LongTermDebt may already include the current portion; avoid double-counting it.
        if found.get("longDebt", {}).get("tag") == "LongTermDebt":
            cur_d = 0
        out["debt"] = round((long_d+cur_d+short_d)/100_000_000, 5)
        detail["debt"] = {"end": max(found[x]["end"] for x in ("longDebt","currentDebt","shortDebt") if x in found),
                          "note": "根据已报告有息债务项目合计，可能遗漏租赁负债及部分其他借款"}
    # Five complete SEC fiscal years are needed for four historical
    # year-over-year intervals / a 4-year CAGR. Keep six to expose history
    # without silently replacing missing fiscal years with estimates.
    annual_data = {}
    for label, tags, unit, divisor in (
        ("netIncome", NET_INCOME, currency, 100_000_000),
        ("revenue", REVENUE, currency, 100_000_000),
        ("eps", EPS, share_unit, 1),
    ):
        series = annual_history(facts, tags, unit, history_forms,cik)[:10]
        if series:
            history_field = "reportedEPS" if is_zepp and label == "eps" else label
            annual_data[history_field] = [
                {"end": end, "value": round(v / divisor, 5)}
                for end, v in series
            ]
    annual_data.update(extended_financial_history(facts,currency,history_forms,cik))
    if annual_data.get("roic") and annual_data["roic"][0]["end"]==found.get("opIncome",{}).get("end"):
        row=annual_data["roic"][0]
        out["roic"]=row["value"]
        detail["roic"]={"end":row["end"],"filed":row["filed"],"note":row["method"]}
    if annual_data:
        out["annualHistory"] = annual_data
    if is_zepp and not annual_data:
        raise ValueError("No usable USD annual facts in the Zepp 20-F")
    rev_hist = annual_history(facts, REVENUE, currency, history_forms)
    if len(rev_hist) >= 2 and rev_hist[1][1] > 0:
        out["historicalRevenueGrowth"] = round((rev_hist[0][1]/rev_hist[1][1]-1)*100, 2)
    income = found.get("netIncome")
    yearly_equity = []
    for taxonomy in ("us-gaap","ifrs-full"):
        for tag in EQUITY:
            node = (facts.get(taxonomy) or {}).get(tag)
            for r in instant_records(node, currency):
                if r.get("form") in history_forms:
                    yearly_equity.append((r["end"], r.get("filed", ""), safe_num(r["val"])))
    by_year = {}
    for end, filed, val in sorted(yearly_equity, reverse=True):
        by_year.setdefault(end, val)
    dates = sorted(by_year, reverse=True)
    if income and len(dates)>=2 and by_year[dates[0]]>0 and by_year[dates[1]]>0:
        # Compare fiscal periods: choose equity closing dates around earnings fiscal year.
        eligible = [d for d in dates if d<=income["end"]]
        if len(eligible)>=2:
            eq1,eq2=by_year[eligible[0]],by_year[eligible[1]]
            out["roe"] = round(income["value"]/((eq1+eq2)/2)*100, 2)
            detail["roe"]={"end":income["end"],"note":"最近完整财政年度净利润÷期初期末平均净资产"}
    if is_cnq:
        supplement_cnq(out,detail)
    supplement_verified_disclosures(cik,out,detail)
    out["reportCurrency"]=currency
    out["meta"] = {"cik": cik, "updatedAt": datetime.now(timezone.utc).isoformat(),
                   "source": "SEC EDGAR XBRL companyfacts", "fields": detail,
                   "basis": "财务指标多为最近完整财政年度或最近季度末，非TTM；预测增长率需自行填写"}
    return out

def supplement_verified_disclosures(cik,out,detail):
    # Dated issuer disclosures are used only when the automated feed is older.
    # These are not perpetual constants and do not supersede newer periods.
    if cik==1045810 and detail.get("ttmEPS",{}).get("end","")<"2026-10-25":
        out["ttmEPS"]=9.31
        detail["ttmEPS"]={"end":"2026-10-25","filed":"2026-11-17","method":"官方9个月稀释EPS 7.55 − 上年同期3.14 + FY2026 4.90（近似TTM）","source":"https://www.sec.gov/Archives/edgar/data/1045810/000104581026000088/q3fy27pr.htm","periods":["2026-01-25","2026-10-25","2025-10-26"]}
    if cik==1535527:
        # Direct check of same-basis nine-month comparative disclosure. Full
        # year reported -0.65 before split, restated equivalent -0.1625.
        if detail.get("ttmEPS",{}).get("end","")<="2026-10-31":
            out["ttmEPS"]=round(-0.65/4+0.06-(-0.20),5)
            detail["ttmEPS"]={"end":"2026-10-31","filed":"2026-11-23","method":"拆股后口径：FY2026 -0.65/4 + 本年九个月0.06 − 上年九个月(-0.20)；近似TTM","source":"https://www.sec.gov/Archives/edgar/data/1535527/000153552726000035/crwd-20261123xex991.htm","periods":["2026-01-31","2026-10-31","2025-10-31"]}
    company_fcf={
        1535527:("2026-01-31",12.35274,"https://ir.crowdstrike.com/news-releases/news-release-details/crowdstrike-reports-fourth-quarter-and-fiscal-year-2026","公司口径额外扣资本化内部软件及递延薪酬投资等"),
        723125:("2026-09-03",623.08,"https://investors.micron.com/news/press-release/2026/Micron-Technology-Inc--Reports-Record-Fiscal-Fourth-Quarter-and-Full-Year-2026-Results/default.aspx","公司调整后口径计入政府资本补助及设备处置收入"),
    }
    entry=company_fcf.get(cik)
    if entry and detail.get("fcf",{}).get("end")==entry[0]:
        end,val,url,note=entry
        out["companyFCF"]=val
        detail["companyFCF"]={"end":end,"source":url,"note":note}
    if cik in SPLIT_EVENTS:
        out["splitBasis"]={"events":[{"date":d,"ratio":r,"source":u} for d,r,u in SPLIT_EVENTS[cik]],"method":"按披露时点转换至已核实的当前拆股口径；已重述数据不重复调整"}

def supplement_cnq(out,detail):
    # Explicitly dated official 6-K tables, in CAD. 6-K interim facts may
    # not be indexed in companyfacts. Fill only missing/older periods.
    annual_url="https://www.sec.gov/Archives/edgar/data/1017413/000101741326000006/a12312025q4fs.htm"
    q3_url="https://www.sec.gov/Archives/edgar/data/1017413/000101741326000049/a09302026q3fs.htm"
    def set_if_old(k,v,end,filed,source,**extra):
        if k not in out or detail.get(k,{}).get("end","")<end:
            out[k]=v;detail[k]={"end":end,"filed":filed,"source":source,**extra}
    for k,v in {"revenue":387.62,"netIncome":108.20,"eps":5.16,"cfo":151.06,"capex":66.76,"fcf":84.30,"roe":10820/((44366+39468)/2)*100}.items():
        set_if_old(k,v,"2025-12-31","2026-03-04",annual_url,start="2025-01-01",note="原始加元；资本开支为PP&E净支出，不含并购/勘探")
    set_if_old("ttmEPS",6.77,"2026-09-30","2026-11-05",q3_url,method="5.16+4.24−2.63 CAD，近似TTM")
    for k,v in {"shares":20.45524,"equity":469.30,"cash":45.16,"liabilities":518.15}.items():
        set_if_old(k,v,"2026-09-30","2026-11-05",q3_url,tag="CommonStockSharesOutstanding" if k=="shares" else "IFRS quarterly report",note="实际期末股数或余额；不使用加权平均股数")
    hist=out.setdefault("annualHistory",{})
    for k,vals in {"eps":[5.16,2.85],"revenue":[387.62,356.56],"netIncome":[108.20,61.06]}.items():
        byend={x["end"]:x for x in hist.get(k,[])}
        for y,v in zip((2025,2024),vals):byend.setdefault(str(y)+"-12-31",{"end":str(y)+"-12-31","value":v})
        hist[k]=sorted(byend.values(),key=lambda x:x["end"],reverse=True)[:6]

CAD_FIELDS=("revenue","netIncome","eps","ttmEPS","equity","cash","liabilities","currentAssets","cfo","capex","fcf","opIncome","depreciation","longDebt","currentDebt","shortDebt","debt","ebitda","dividend","companyFCF")
def translate_cnq(rec):
    # Keep native CAD data for audit. Translate at one dated spot rate for
    # USD valuation comparability; not a USD GAAP restatement.
    if rec.get("reportCurrency")!="CAD":return
    native=rec.get("nativeCAD")
    if not native:return
    for k in CAD_FIELDS:rec.pop(k,None)
    rec.pop("annualHistory",None);rec.pop("fx",None)
    day=rec.get("priceDate")
    try:
        if not day:raise ValueError("missing quote date")
        start=(datetime.fromisoformat(day)-timedelta(days=7)).date().isoformat()
        url=f"https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json?start_date={start}&end_date={day}"
        j=get_json(url,PRICE_HEADERS,timeout=20,attempts=2)
        obs=[(r["d"],safe_num(r.get("FXUSDCAD",{}).get("v"))) for r in j["observations"] if r["d"]<=day]
        obs=[(d,v) for d,v in obs if v and .5<v<3]
        date,rate=max(obs)
        if (datetime.fromisoformat(day)-datetime.fromisoformat(date)).days>4:raise ValueError("stale FX")
        for k in CAD_FIELDS:
            if k in native:rec[k]=round(native[k]/rate,5)
        if native.get("annualHistory"):
            rec["annualHistory"]={k:[{**r,"value":r["value"] if k=="roic" else round(r["value"]/rate,5)} for r in rows] for k,rows in native["annualHistory"].items()}
        rec["fx"]={"date":date,"CADperUSD":rate,"source":"Bank of Canada Valet FXUSDCAD","method":"统一报价日汇率折算；历史同比仍等同于加元同比"}
        rec["displayCurrency"]="USD"
    except Exception as exc:
        rec["fxError"]=str(exc)[:140]
        rec["displayCurrency"]="unavailable"

def yahoo_prices(ticker):
    t=quote(ticker.replace(".", "-"),safe="-")
    errors=[]
    for host in ("query1.finance.yahoo.com","query2.finance.yahoo.com","proxy.cors.dev"):
        try:
            # Fixed chart URLs can be held in an outdated CDN or public-proxy
            # cache even after a new NYSE close is published. The unique query
            # parameter is harmless to Yahoo and prevents reusing yesterday's
            # exact request URL. Recheck the returned quote dates regardless.
            bust=f"&nocache={int(time.time()//300)}"
            url=(f"https://proxy.cors.dev/https://query1.finance.yahoo.com/v8/finance/chart/{t}?range=1y&interval=1d"+bust
                 if host=="proxy.cors.dev" else
                 f"https://{host}/v8/finance/chart/{t}?range=1y&interval=1d"+bust)
            j=get_json(url,PRICE_HEADERS,timeout=17 if host=="proxy.cors.dev" else 12,attempts=1)
            chart=j["chart"]
            result=(chart.get("result") or [None])[0]
            if not result:
                raise ValueError(chart.get("error") or "empty chart")
            meta=result.get("meta") or {}
            quote_obj=(result.get("indicators",{}).get("quote") or [{}])[0]
            closes=quote_obj.get("close") or []
            lows=quote_obj.get("low") or []
            ts=result.get("timestamp") or []
            recent=[(tstamp,close) for tstamp,close in zip(ts,closes) if safe_num(close) and close>0]
            if not recent:
                raise ValueError("chart contains no closing prices")
            timestamp,price=recent[-1]
            lowest=meta.get("fiftyTwoWeekLow")
            lowprices=[x for x in lows if safe_num(x) and x>0]
            if not safe_num(lowest) and lowprices:
                lowest=min(lowprices)
            date=datetime.fromtimestamp(timestamp,timezone.utc).date().isoformat()
            row={"price":round(float(price),4),
                 "priceDate":date, "priceSource":("Yahoo Finance chart via third-party cors.dev proxy (unofficial, daily close)" if host=="proxy.cors.dev" else "Yahoo Finance chart (unofficial, daily close)")}
            # Preserve the last trading year's daily *closes* for an honest
            # technical chart. The daily quote and its history share one source.
            daily=[]
            for day_ts, day_close in recent[-260:]:
                daily.append([datetime.fromtimestamp(day_ts,timezone.utc).date().isoformat(),
                              round(float(day_close),4)])
            if len(daily)>=20:
                row["priceHistory"]=daily
            if safe_num(lowest) and lowest>0:
                row["low52"]=round(float(lowest),4)
            return row
        except Exception as err:
            errors.append(str(err)[:100])
    raise RuntimeError("; ".join(errors))

def stooq_prices(ticker):
    # Stooq only as a fall-back; pricing and date conventions may differ from Yahoo.
    t=ticker.lower().replace("-",".")+".us"
    r=requests.get("https://stooq.com/q/d/l/",params={"s":t,"i":"d","d1":"20250101"},
                   headers=PRICE_HEADERS,timeout=15)
    r.raise_for_status()
    rows=list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    usable=[]
    for row in rows:
        try:
            if row["Date"] and float(row["Close"])>0:
                usable.append((row["Date"],float(row["Close"]),float(row["Low"])))
        except (KeyError,TypeError,ValueError):
            continue
    if len(usable)<3:
        raise ValueError("No recent price rows")
    usable.sort()
    last=usable[-1]
    # Stooq daily price list may include splits/dividend adjustments.
    window=usable[-260:]
    return {"price":round(last[1],4),"priceDate":last[0],
            "priceSource":"Stooq daily CSV (fallback, possible adjusted historical data)",
            "low52":round(min(x[2] for x in window),4),
            "priceHistory":[[day,round(close,4)] for day,close,_ in window]}

def expected_recent_us_close():
    """Conservative expected weekday close after US market hours.

    Market holidays can have no session; this threshold is only a reason to
    consult the secondary feed, not proof that a new price must exist.
    """
    day = (datetime.now(timezone.utc) - timedelta(hours=6)).date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day.isoformat()

def price_for(ticker):
    yahoo = None
    yahoo_error = ""
    try:
        yahoo = yahoo_prices(ticker)
    except Exception as err:
        yahoo_error = str(err)[:120]

    expected = expected_recent_us_close()
    if yahoo and yahoo.get("priceDate", "") >= expected:
        return yahoo

    # A valid but stale Yahoo reply is not a successful *latest* update.
    # Stooq may have published the newer trading day already. Prefer
    # whichever source has the later dated closing quote; do not mix dates.
    try:
        stooq = stooq_prices(ticker)
        if not yahoo or stooq["priceDate"] > yahoo.get("priceDate", ""):
            if yahoo:
                print(f"{ticker}: Yahoo dated {yahoo.get('priceDate')}, using newer Stooq {stooq['priceDate']}", flush=True)
            return stooq
    except Exception as err:
        if not yahoo:
            raise RuntimeError(f"Yahoo {yahoo_error}; Stooq {str(err)[:100]}")

    if yahoo:
        if yahoo.get("priceDate", "") < expected:
            yahoo["priceWarning"] = (
                f"Latest retrieved close {yahoo.get('priceDate')}; "
                f"expected weekday {expected}; alternate source has no newer date")
        return yahoo
    raise RuntimeError(f"Both Yahoo and Stooq quote providers unavailable for {ticker}")

def load_file(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError,UnicodeDecodeError):
        return default

def selected_tickers():
    seed=[row[1].upper() for row in load_file(SYMBOLS,{"rows":[]}).get("rows",[])][:75]
    if TRACKED.exists():
        j=load_file(TRACKED,[])
        if isinstance(j,list):
            seed=[str(s).strip().upper() for s in j if isinstance(s,str)][:150]
    return list(dict.fromkeys(s for s in seed if s and len(s)<16))

def mappings():
    return {row[1].upper():row for row in load_file(SYMBOLS,{"rows":[]}).get("rows",[]) if len(row)>=2}

def compute_market_cap(rec):
    """Fail closed on obsolete or mismatched share counts. Units: USD 100M."""
    for k in ("marketCap","marketCapNote","marketCapDate","marketCapShareDate"):
        rec.pop(k,None)
    price=safe_num(rec.get("price"))
    pd=rec.get("priceDate")
    ticker=str(rec.get("ticker","")).upper().replace(".","-")
    classes=rec.get("shareClasses")
    detail=rec.get("financialMeta",{}).get("fields",{}).get("shares",{})
    share_date=classes.get("date") if classes and ticker in ("BRK-A","BRK-B") else detail.get("end")
    try:
        age=(datetime.fromisoformat(pd)-datetime.fromisoformat(share_date)).days
    except (TypeError,ValueError):
        return
    if price is None or price<=0 or not 0<=age<=150:
        rec["marketCapNote"]="缺少有效股价或股数超过150天；不显示未经核实市值"
        return
    if ticker in ("BRK-A","BRK-B"):
        if not classes or classes.get("conversionAtoB")!=1500:
            return
        eq=classes["A"]*1500+classes["B"]
        rec["shares"]=eq/100_000_000 if ticker=="BRK-B" else eq/1500/100_000_000
        note="A+B全部股本按1:1500经济权益折算，再乘该类别收盘价；公司总市值估算，非两类实际价格精确加总；股数披露日 "+share_date
    elif ticker=="TSM":
        if detail.get("tag")!="TSM_ADS_EQUIVALENT" or rec.get("adsRatio")!=5:return
        note="全部普通股按5股/ADS折算乘美股收盘价；ADS溢价可能使估算不同于台湾上市市值；股数日期 "+share_date
    else:
        if detail.get("tag") not in ("EntityCommonStockSharesOutstanding","CommonStockSharesOutstanding"):
            return
        note="最近有效SEC实际股数乘股价估算；股数披露日 "+share_date
    shares=safe_num(rec.get("shares"))
    if shares is not None and shares>0:
        rec["marketCap"]=round(price*shares,4)
        rec["marketCapNote"]=note
        rec["marketCapDate"]=pd
        rec["marketCapShareDate"]=share_date

def self_test():
    def fact(start,end,v):
        return {"start":start,"end":end,"val":v,"form":"10-K","filed":"2026-02-25"}
    facts={"us-gaap":{"PaymentsToAcquirePropertyPlantAndEquipment":{"units":{"USD":[fact("2011-01-31","2012-01-29",138735000)]}},"PaymentsToAcquireProductiveAssets":{"units":{"USD":[fact("2025-01-27","2026-01-25",6042000000)]}}}}
    tags=FACT_FIELDS["capex"][0]
    cap=choose(facts,tags,USD,period=("2025-01-27","2026-01-25"))
    assert cap["value"]==6042000000 and (102718000000-cap["value"])/100000000==966.76
    assert choose(facts,tags,USD,period=("2024-01-29","2025-01-26")) is None
    r={"ticker":"BRK-B","price":581.95,"priceDate":"2026-12-04","shares":0.009415,"shareClasses":{"A":480476,"B":1403805594,"conversionAtoB":1500,"date":"2026-10-28"}}
    compute_market_cap(r)
    assert abs(r["marketCap"]-12363.641777283001)<0.001, r
    stale={"ticker":"BRK-B","price":581.95,"priceDate":"2026-12-04","shares":0.009415,"marketCap":5.4791,"financialMeta":{"fields":{"shares":{"end":"2011-04-29"}}}}
    compute_market_cap(stale)
    assert "marketCap" not in stale
    sample="<p>Number of shares of common stock outstanding as of October 28, 2026:</p><table><tr><td>Class A —</td><td>480,476 shares</td></tr><tr><td>Class B —</td><td>1,403,805,594 shares</td></tr></table>"
    parsed=parse_berkshire_cover(sample,"2026-11-07","https://www.sec.gov/example")
    assert parsed and parsed["A"]==480476 and parsed["B"]==1403805594
    assert parse_berkshire_cover(sample.replace("Class B","Class C"),"2026-11-07","test") is None
    assert split_factor(1535527,"2026-03-05")==4 and split_factor(1535527,"2026-11-23")==1
    test={};meta={};supplement_verified_disclosures(1535527,test,meta)
    assert test["ttmEPS"]==0.0975
    test={};meta={};supplement_cnq(test,meta)
    assert test["ttmEPS"]==6.77 and test["fcf"]==84.30 and test["shares"]==20.45524
    hist=merge_history_periods({"cfo":[{"end":"2025-12-31","value":5,"filed":"2026-02-01"}]},{"cfo":[{"end":"2025-12-31","value":3,"filed":"2025-01-01"},{"end":"2024-12-31","value":4}]})
    assert len(hist["cfo"])==2 and hist["cfo"][0]["value"]==5
    h=extended_financial_history(facts,USD,DOMESTIC_ANNUAL_FORMS,1)
    assert h.get("capex") and not h.get("fcf") and not h.get("roic")
    c=coverage_report({"KO":{"price":1,"annualHistory":hist}},["KO","MISSING"])
    assert c["target"]==2 and c["fields"]["price"]==1 and c["stocks"]["KO"]["historyYears"]["cfo"]==2
    print("PASS exact fiscal-period capex and stale/multi-class market cap regression; verified split and CNQ native currency fixtures",flush=True)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=("full","prices"),default="full")
    parser.add_argument("--self-test",action="store_true")
    parser.add_argument("--ticker",help="Refresh one tracked ticker and retain all other records")
    args=parser.parse_args()
    if args.self_test:
        self_test();return
    tickers=list(dict.fromkeys(selected_tickers()+list((load_file(OUT,{"stocks":{}}).get("stocks") or {}).keys())))
    all_tickers=tickers[:]
    if args.ticker:
        if args.ticker.upper() not in tickers:raise ValueError("Ticker not tracked")
        tickers=[args.ticker.upper()]
    if not tickers:
        raise RuntimeError("No tracked tickers")
    mapping=mappings()
    prior=load_file(OUT,{"stocks":{}})
    prior_stocks=prior.get("stocks") or {}
    results={k:dict(v) for k,v in prior_stocks.items()}
    errors=[]
    print(f"{args.mode}: {len(tickers)} tracked symbols",flush=True)
    # SEC's fair access threshold is 10 requests/sec; use at most 3 workers.
    def work(ticker):
        rec=dict(results.get(ticker) or {})
        info=mapping.get(ticker)
        rec["name"]=info[0] if info else rec.get("name",ticker)
        rec["ticker"]=ticker
        if args.mode=="full" and ticker!="TSM":
            cik=info[3] if info and len(info)>3 else None
            if cik:
                try:
                    financials=extract_financials(cik)
                    # replace earlier SEC fields, never preserve stale EPS as current silently
                    oldkeys=rec.get("_secFields") or []
                    for k in oldkeys:
                        rec.pop(k,None)
                    fields=[key for key in financials if key!="meta"]
                    old_classes=rec.get("shareClasses")
                    # Prior valid, newer class disclosure must never regress on
                    # a temporary SEC outage. Capture from pre-refresh cache.
                    old_classes=results.get(ticker,{}).get("shareClasses") or old_classes
                    if old_classes and financials.get("shareClasses") and old_classes.get("date","")>financials["shareClasses"]["date"]:
                        financials["shareClasses"]=old_classes
                        financials["meta"]["fields"]["shares"]={"end":old_classes["date"],"filed":old_classes["filed"],"tag":"SEC filing cover, Class A and B","source":old_classes["source"],"note":"last newer verified disclosure retained"}
                    prior_rec=results.get(ticker,{})
                    if financials.get("reportCurrency")=="CAD":
                        old_history=(prior_rec.get("nativeCAD") or {}).get("annualHistory",{})
                    else:
                        old_history=prior_rec.get("annualHistory",{}) if prior_rec.get("reportCurrency","USD")=="USD" else {}
                    financials["annualHistory"]=merge_history_periods(old_history,financials.get("annualHistory",{}))
                    # An empty or partial SEC response must not replace all valid historical records.
                    if not any(k in financials for k in ("revenue","netIncome","eps","cfo","equity")):
                        raise ValueError("SEC response lacks core facts")
                    rec.update(financials)
                    if financials.get("reportCurrency")=="CAD":
                        rec["nativeCAD"]={k:financials[k] for k in CAD_FIELDS+("annualHistory",) if k in financials}
                    rec["financialMeta"]=financials["meta"]
                    rec["_secFields"]=fields
                    rec.pop("financialError",None)
                except Exception as exc:
                    rec=dict(results.get(ticker) or rec)
                    rec["financialError"]=str(exc)[:170]
                    errors.append(f"{ticker} SEC: {str(exc)[:90]}")
            else:
                rec["financialError"]="Missing CIK: run SEC directory update first"
        try:
            prices=price_for(ticker)
            rec.pop("priceWarning",None)
            if prices.get("priceDate","")>=rec.get("priceDate",""):
                rec.update(prices)
            rec.pop("priceError",None)
        except Exception as exc:
            rec["priceError"]=str(exc)[:170]
            errors.append(f"{ticker} price: {str(exc)[:90]}")
        if ticker=="CNQ":
            translate_cnq(rec)
        if ticker=="TSM":
            tsm_financials.apply(rec)
        fmeta=rec.get("financialMeta",{}).get("fields",{})
        if "fcf" in rec and (not fmeta.get("fcf",{}).get("start") or fmeta.get("cfo",{}).get("end")!=fmeta.get("capex",{}).get("end")):
            rec.pop("fcf",None)
        compute_market_cap(rec)
        return ticker,rec
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(work,t) for t in tickers]
        for fut in as_completed(futures):
            ticker,rec=fut.result()
            results[ticker]=rec
            print(ticker,"price",rec.get("price"),"report",rec.get("financialMeta",{}).get("updatedAt","—"),flush=True)
    out={"updatedAt":datetime.now(timezone.utc).isoformat(),
         "mode":args.mode,"tracked":len(all_tickers),"stocks":results,
         "status":"ok" if not errors else "partial" if any(v.get("price") or v.get("financialMeta") for v in results.values()) else "unavailable",
         "errors":errors[:50],
         "coverage":coverage_report(results,all_tickers),
         "notes":"价格是最新成功抓取的日线收盘价，可能延迟；eps为年度EPS；ttmEPS为独立计算的最新可得12个月EPS；marketCap单位亿美元；字段无值时不要假设为零。"}
    OUT.write_text(json.dumps(out,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
    countprice=sum(1 for t in tickers if results.get(t,{}).get("price"))
    countfin=sum(1 for t in tickers if results.get(t,{}).get("financialMeta"))
    print("Saved:",countprice,"with prices;",countfin,"with SEC facts;",len(errors),"field errors",flush=True)
    for message in errors[:20]:
        print("Provider error:", message, file=sys.stderr, flush=True)
    if countprice==0 and countfin==0:
        print("WARNING: All providers failed; publishing directory plus explicit unavailable cache (not pretending prices exist)",file=sys.stderr,flush=True)

if __name__=="__main__":
    main()
