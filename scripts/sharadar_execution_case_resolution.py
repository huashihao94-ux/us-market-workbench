"""Resolve known no-fill and delayed-distribution cases without inventing fills.
Only aggregate counts are published; original archive identities and price data
remain encrypted. This is a targeted reconciliation, NOT a new return replay.
"""
import collections, datetime as dt, json, math, pathlib, sys, re
import duckdb
from sharadar_private_read import restore,attach,encrypt_output
from sharadar_factor_sec_leads import cik_from_sec_url,missing_entry_gate,ENTRY_TERMINATION

TERMINATIONS={**ENTRY_TERMINATION,
    "0000909109":("PHLY","2008-12-01",True,"https://www.sec.gov/Archives/edgar/data/909109/000089322008003112/w71812exv99w1.htm"),
    "0000350563":("TE","2016-07-01",True,"https://www.sec.gov/Archives/edgar/data/350563/000119312516639262/d210786d8k.htm"),
    "0000102741":("VAL","2017-06-01",True,"https://www.sec.gov/Archives/edgar/data/102741/000119312517191056/d383000d8k.htm"),
}
BUD_SOURCES=["https://www.sec.gov/Archives/edgar/data/310569/000095013708013967/c47821e8vk.htm",
             "https://www.sec.gov/Archives/edgar/data/310569/000095013708013472/c47434e10vq.htm"]

def cash_claim_at_exit(raw_entry, cash, dividend, exit_date, pay_date):
    if not all(math.isfinite(x) and x>0 for x in (raw_entry,cash,dividend)):
        raise ValueError("invalid amounts")
    # Legal cash claim / dividend receivable valuation. No credit date for merger
    # consideration is inferred. Even accrued confirmed rights are not buying power.
    return {"economicHoldingReturn":(cash+dividend)/raw_entry-1,
            "mergerClaimPerShare":cash,
            "dividendReceivablePerShare":dividend if exit_date<pay_date else 0,
            "scheduledDividendPaymentDate":str(pay_date),
            "cashAvailableAtExitVerified":False,
            "formalExecutionSuccess":False}

def test():
    a=cash_claim_at_exit(70,70,.37,dt.date(2008,12,1),dt.date(2008,12,9))
    assert abs(a["economicHoldingReturn"]-.37/70)<1e-12
    assert a["dividendReceivablePerShare"]==.37 and not a["formalExecutionSuccess"]
    assert missing_entry_gate("TE","2016-07-01","2016-06-30",TERMINATIONS["0000350563"])=="terminal_before_scheduled_buy"
    assert missing_entry_gate("TE","2016-07-01","2016-07-01",TERMINATIONS["0000350563"])!="terminal_before_scheduled_buy"

def main(root,out):
    test()
    restore(root/"replay.enc",root/"replay.json")
    a=json.loads((root/"replay.json").read_text())
    rows=a["anomalyRecords"]
    assert a["validMonths"]==272 and len(rows)==41 and len({r["month"] for r in rows})==40
    db=duckdb.connect(); attach(db,root,"tickers");attach(db,root,"actions");attach(db,root,"stocks")
    counts=collections.Counter(); results=[]
    for row in rows:
        case={"month":row["month"],"ticker":row["ticker"],"status":"remaining_unresolved","formalExecutionSuccess":False}
        results.append(case)
        ids={str(x.get("permaticker") or "").strip() for x in row["identities"]}-{""}
        if len(ids)!=1:continue
        ident=next(iter(ids))
        meta=db.execute("""SELECT DISTINCT secfilings,CAST(lastpricedate AS VARCHAR) FROM tickers
           WHERE lower("table") IN ('stocks','sep','sharadar/sep') AND trim(ticker)=? AND trim(permaticker)=?""",[row["ticker"],ident]).fetchall()
        ciks={cik_from_sec_url(u) for u,_ in meta}
        if len(ciks)!=1 or None in ciks:continue
        cik=next(iter(ciks)); case["cik"]=cik
        stamps={d for _,d in meta}
        if not row["entry_present"] and not row["exit_present"] and cik in TERMINATIONS and len(stamps)==1 and None not in stamps:
            rule=TERMINATIONS[cik]
            reason=missing_entry_gate(row["ticker"],row["entry_date"],next(iter(stamps)),rule)
            case["gate"]=reason
            if reason=="terminal_before_scheduled_buy":
                case.update(status="verified_no_market_fill",source=rule[-1])
                continue
        # The archive has a positive mark for legacy Coherent on the legal
        # pre-open closing date. That is an inconsistent quote, not a buy.
        if cik=="0000021510" and re.fullmatch(r"COHR[0-9]*",row["ticker"]) and row["entry_date"]>="2022-07-01":
            case.update(status="contradictory_entry_quote_no_fill_review",source="https://www.nasdaqtrader.com/TraderNews.aspx?id=eca2022-159")
            continue
        # Old common BUD, not reused ADR. Separate the dividend that was
        # earned before the merger but payable after the original exit.
        if cik=="0000310569" and re.fullmatch(r"BUD[0-9]*",row["ticker"]) and row["month"]=="2008-11" and row["entry_present"] and not row["exit_present"]:
            e,x=map(dt.date.fromisoformat,(row["entry_date"],row["exit_date"]))
            if not e<dt.date(2008,11,6)<dt.date(2008,11,18)<x<dt.date(2008,12,9):continue
            q=db.execute("SELECT try_cast(closeunadj AS DOUBLE) FROM stocks WHERE trim(ticker)=? AND try_cast(date AS DATE)=?",[row["ticker"],e]).fetchall()
            acts=db.execute("""SELECT lower(trim(action)),try_cast(date AS DATE),try_cast(value AS DOUBLE) FROM actions WHERE trim(ticker)=?
                AND try_cast(date AS DATE)>? AND try_cast(date AS DATE)<=?""",[row["ticker"],e,x]).fetchall()
            cash=[(d,v) for k,d,v in acts if k=="acquisitioncash"]
            allowed={"acquisitioncash","delisted","tickerchangeto","tickerchangefrom","mergerto","acquisitionby"}
            if len(q)!=1 or q[0][0] is None or not math.isfinite(q[0][0]) or q[0][0]<=0:continue
            if stamps!={"2008-11-17"} or len(cash)!=1 or cash[0][0]!=dt.date(2008,11,17) or cash[0][1] is None or not math.isclose(cash[0][1],70.,abs_tol=.0001):continue
            if any(k not in allowed for k,_,_ in acts):continue
            case.update(status="economic_claim_reconciled_cash_availability_unverified",claim=cash_claim_at_exit(q[0][0],70,.37,x,dt.date(2008,12,9)),sources=BUD_SOURCES)
    counts.update(x["status"] for x in results)
    assert sum(counts.values())==41
    summary={"baselineMonths":272,"expectedMonths":312,"caseCounts":dict(counts),
        "noFillMonths":len({x["month"] for x in results if x["status"]=="verified_no_market_fill"}),
        "formalExecutionRepairs":0,"noFullReplay":True}
    p=root/"case-dispositions.json";p.write_text(json.dumps({"summary":summary,"cases":results}))
    encrypt_output(p,out);print(json.dumps(summary),flush=True)
if __name__=="__main__":
    main(pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[2]))
