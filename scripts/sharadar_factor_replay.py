"""Private historical replay, provisional until historical universe, PIT and corporate actions are certified.
Every month is audited; missing executions/returns are never silently dropped.
"""
import pathlib,sys,json,datetime,statistics,math,re,collections,traceback
from urllib.request import urlopen
from io import BytesIO
from zipfile import ZipFile, BadZipFile
import csv
import duckdb
from sharadar_private_read import restore,attach,encrypt_output
from sharadar_factor_preview import num,positive,capped,ranks
from sharadar_factor_cash_exit import CASH_EVENTS,ReviewedClosing,check_cash_exit,non_cash_action_pairs,reviewed_cash_raw_result,VAL_CANCELLED_DIVIDEND_RELEASE
from sharadar_factor_sec_leads import cik_from_sec_url

def author_last_trade_return(db, ticker, identity, entry, exit):
    """Research only: author computes delisted stock returns to the final trade.
    Preserve exact original identity, same adjusted series, observed terminal
    quote and terminal event; never substitute this for executable proceeds.
    """
    entry_day,exit_day=map(datetime.date.fromisoformat,(entry,exit))
    if entry_day>=exit_day:
        return None,"invalid_holding_window"
    meta=db.execute("""SELECT ticker,first_date,last_date FROM execution_identity
        WHERE id=? AND first_date<=? AND last_date BETWEEN ? AND ?""",
        [identity,entry_day,entry_day,exit_day]).fetchall()
    if not meta:
        return None,"no_identity_terminal_in_window"
    terminal={"acquisitioncash","acquisitionstock","acquisitionelectcash","acquisitionelectstock",
              "acquisitionby","mergerto","delisted","regulatorydelisting","bankruptcyliquidation"}
    accepted=[]
    gates=[]
    for alias,first,last in meta:
        if last>=exit_day:
            gates.append("terminal_not_before_scheduled_exit");continue
        # Every alias under this permanent ID must cease quoting after this date.
        # Refuse ticker reuse or a surviving same-class successor. Use raw
        # metadata here, not the replay's filtered execution-price table.
        later=db.execute("""SELECT 1 FROM stocks s JOIN
            (SELECT DISTINCT trim(ticker) AS ticker FROM tickers
             WHERE trim(permaticker)=? AND lower("table") IN ('stocks','sep','sharadar/sep')) m
            ON trim(s.ticker)=m.ticker
            WHERE try_cast(s.date AS DATE)>? AND try_cast(s.date AS DATE)<=?
              AND isfinite(try_cast(s.closeadj AS DOUBLE)) AND try_cast(s.closeadj AS DOUBLE)>0
            LIMIT 1""",[identity,last,exit_day]).fetchone()
        if later:
            gates.append("same_identity_quoted_after_terminal");continue
        days={entry_day,last}
        raw=db.execute("""SELECT try_cast(date AS DATE),try_cast(closeadj AS DOUBLE)
             FROM stocks WHERE trim(ticker)=? AND try_cast(date AS DATE) IN (?,?)""",
            [alias,entry_day,last]).fetchall()
        q={d:p for d,p in raw}
        if len(raw)!=len(q) or set(q)!=days or not all(positive(p) and math.isfinite(p) for p in q.values()):
            gates.append("missing_or_duplicate_original_series_quotes");continue
        events=db.execute("""SELECT DISTINCT lower(trim(action)),try_cast(date AS DATE)
            FROM actions WHERE trim(ticker)=? AND try_cast(date AS DATE) BETWEEN ? AND ?""",
            [alias,entry_day,exit_day]).fetchall()
        if not any(c in terminal and d>=last-datetime.timedelta(days=1) for c,d in events):
            gates.append("no_dated_terminal_event");continue
        ret=q[last]/q[entry_day]-1
        if not math.isfinite(ret) or not -1<=ret<=2:
            gates.append("extreme_terminal_return_requires_validation");continue
        accepted.append((alias,last.isoformat(),ret))
    original=[x for x in accepted if x[0]==ticker]
    if len(original)==1:return original[0],"verified_original_terminal_quote"
    if len(accepted)==1:return accepted[0],"verified_same_identity_terminal_quote"
    if accepted:return None,"ambiguous_terminal_series"
    return None,",".join(sorted(set(gates))) or "unverified_terminal_quote"

def select(rows,history,asof):
    basic=[]
    for r in rows:
        r["cap"]=num(r.get("marketcap"))
        if r.get("category") not in ("Domestic Common Stock","Domestic Common Stock Primary Class") or not positive(r["cap"]):continue
        if not r.get("permaticker") or re.search(r"\bLP\.?$",str(r.get("name","")).strip(),re.I):continue
        # Do NOT filter by current delisting status in a historical replay.
        basic.append(r)
    ny=sorted(r["cap"] for r in basic if r.get("exchange")=="NYSE")
    if len(ny)<100:raise ValueError("universe")
    p=(len(ny)-1)*.7;i=int(p);cut=ny[i]+(ny[min(i+1,len(ny)-1)]-ny[i])*(p-i)
    pool=[];day=datetime.date.fromisoformat(asof)
    for r in basic:
        if r["cap"]<cut or r["n20"]!=20 or (num(r["average_dollar_volume20"]) or 0)<5e6:continue
        if not positive(num(r["quarter_profit"])) or not positive(num(r["ttm_profit"])):continue
        try:
            if any(not 0<=(day-datetime.date.fromisoformat(r[k])).days<=270 for k in ("quarter_filing","ttm_filing")):continue
        except (ValueError,TypeError):continue
        r["vol"]=num(r["raw_daily_vol252"])
        if r["return_count252"]<126 or r["extreme_returns252"] or not positive(r["vol"]):continue
        r["mom"]=num(r["momentum_12_1_unchecked"]);r["ranks"]=[]
        for k in ("pe","pb","ps","evebitda"):r[k]=num(r[k])
        pool.append(r)
    if len({r["permaticker"] for r in pool})!=len(pool):raise ValueError("identity")
    for k in ("pe","pb","ps","evebitda"):ranks(pool,k)
    # Source permits averaging available positive multiples, rather than requiring all four.
    value=sorted((r for r in pool if r["ranks"]),key=lambda r:(-statistics.mean(r["ranks"]),r["ticker"]))[:10]
    m=day.year*12+day.month-1
    eligible=[]
    for r in pool:
        a=[history.get((r["ticker"],i)) for i in range(m-12,m)]
        if r["mom"] is not None and all(positive(v) for v in a) and all(abs(y/x-1)<=25 for x,y in zip(a,a[1:])):eligible.append(r)
    momentum=sorted(eligible,key=lambda r:(-r["mom"],r["ticker"]))[:10]
    low=[];seen=set()
    for r in sorted(pool,key=lambda r:(r["vol"],r["ticker"])):
        ind=r.get("famaindustry")
        if not ind or ind in seen or r["zero_returns252"]>r["return_count252"]/2:continue
        seen.add(ind);low.append(r)
        if len(low)==10:break
    legs={}
    for key,rows_in_leg in (("value",value),("momentum",momentum),("lowvol",low)):
        identities={r["ticker"]:r for r in rows_in_leg}
        if len(identities)!=len(rows_in_leg):
            raise ValueError("duplicate selected ticker")
        legs[key]=[{**h,"permaticker":identities[h["ticker"]]["permaticker"],
                   "name":identities[h["ticker"]].get("name")} for h in capped(rows_in_leg)]
    return legs
def monthindex(s):
    y,m=map(int,s[:7].split("-"));return y*12+m-1
RF_URL="https://mba.tuck.dartmouth.edu/Pages/Faculty/Ken.French/Data_Library/Historical_Archives/09%202026%20Update/ftp/F-F_Research_Data_Factors_CSV.zip"

def parse_monthly_rf(payload):
    result={}
    with ZipFile(BytesIO(payload)) as z:
        names=[name for name in z.namelist() if name.lower().endswith(".csv")]
        if len(names)!=1 or z.getinfo(names[0]).file_size>2_000_000: raise ValueError("invalid RF archive")
        data=z.read(names[0]).decode("utf-8-sig")
    header=False
    for raw in csv.reader(data.splitlines()):
        fields=[x.strip() for x in raw]
        if not header:
            header=fields==["","Mkt-RF","SMB","HML","RF"]
            continue
        if not fields or not re.fullmatch(r"\d{6}",fields[0]):
            if result:break
            continue
        if len(fields)!=5:raise ValueError("invalid RF row")
        month=datetime.datetime.strptime(fields[0],"%Y%m").strftime("%Y-%m")
        v=float(fields[4])
        if month in result or not math.isfinite(v) or v in (-99.99,-999):raise ValueError("invalid monthly RF")
        result[month]=v/100
    if not result:raise ValueError("no monthly RF rows")
    return result

def monthly_rf(expected):
    try:
        with urlopen(RF_URL,timeout=20) as response:
            payload=response.read(2_000_001)
        if len(payload)>2_000_000:raise ValueError("invalid RF archive size")
        values=parse_monthly_rf(payload)
        if max(values)!="2026-08":raise ValueError("wrong RF archive vintage")
        available=[m for m in expected if m in values]
        if len(available)!=len(expected):
            return None,{"status":"withheld_incomplete_official_series","matchedMonths":len(available)}
        return values,{"status":"ready","matchedMonths":len(available),"start":available[0],"end":available[-1]}
    except (OSError,ValueError,UnicodeError,KeyError,RuntimeError,BadZipFile) as e:
        return None,{"status":"withheld_official_series_unavailable","errorType":type(e).__name__}

def metrics(rows,keys,rf=None):
    months=[r["month"] for r in rows]
    aligned=(rf is not None and len(months)>=2 and all(m in rf for m in months)
             and all(monthindex(b)==monthindex(a)+1 for a,b in zip(months,months[1:])))
    out={}
    for k in keys:
        nav=peak=1.;dd=0.;curve=[];a=[]
        for r in rows:
            v=r["returns"][k];a.append(v);nav*=1+v;peak=max(peak,nav);dd=min(dd,nav/peak-1)
            curve.append({"month":r["month"],"nav":nav})
        excess=[v-rf[m] for v,m in zip(a,months)] if aligned else []
        sd=statistics.stdev(excess) if excess else 0.
        sharpe=statistics.mean(excess)/sd*math.sqrt(12) if sd>0 else None
        out[k]={"months":len(a),"cagr":nav**(12/len(a))-1,"maxDrawdown":dd,"annualVol":statistics.stdev(a)*math.sqrt(12) if len(a)>1 else None,"sharpe":sharpe,"curve":curve}
    return out
def prepare_execution_identity(db):
    """Bind archive quotes to stable share-class IDs; never guess a recycled ticker."""
    db.execute("""
      CREATE TEMP TABLE execution_identity AS
      WITH meta AS (
        SELECT trim(ticker) AS ticker, nullif(trim(permaticker), '') AS id,
               try_cast(firstpricedate AS DATE) AS first_date,
               try_cast(lastpricedate AS DATE) AS last_date
        FROM tickers WHERE lower("table") IN ('stocks','sep','sharadar/sep')
      )
      SELECT ticker, min(id) AS id, min(first_date) AS first_date, max(last_date) AS last_date
      FROM meta GROUP BY ticker
      HAVING count(DISTINCT id)=1 AND count(*)=count(id)
         AND count(*)=count(first_date) AND count(*)=count(last_date)
         AND min(first_date)<=max(last_date)
    """)
    db.execute("""
      CREATE TEMP TABLE execution_prices AS
      SELECT m.id, m.ticker, s.date, min(try_cast(s.closeadj AS DOUBLE)) AS p
      FROM stocks s JOIN execution_days e ON s.date=e.d
      JOIN execution_identity m ON s.ticker=m.ticker
      WHERE try_cast(s.date AS DATE) BETWEEN m.first_date AND m.last_date
      GROUP BY m.id,m.ticker,s.date
      HAVING count(*)=1 AND isfinite(min(try_cast(s.closeadj AS DOUBLE)))
        AND min(try_cast(s.closeadj AS DOUBLE))>0
    """)

def resolve_execution(db, holdings, entry, exit):
    # One ticker must carry both closes, so the adjusted-price denominator and
    # numerator use a consistent source series. Joining different alias levels
    # could create a false return if the vendor adjusted each series separately.
    ids=sorted(set(holdings.values()))
    rows=db.execute(
        "SELECT id,ticker,date,p FROM execution_prices "
        "WHERE date IN (?,?) AND id IN (SELECT unnest(?))", [entry,exit,ids]
    ).fetchall()
    quotes=collections.defaultdict(dict)
    for id,t,d,p in rows:
        quotes[id][t,d]=p
    resolved={}
    for t,id in holdings.items():
        q=quotes[id]
        complete=sorted(alias for alias,d in q if d==entry and (alias,exit) in q)
        chosen=t if t in complete else complete[0] if len(complete)==1 else None
        resolved[t]={"ticker":chosen,"entry":q.get((chosen or t,entry)),
                     "exit":q.get((chosen or t,exit)),
                     "reason":("exact_series" if chosen==t else "verified_alias" if chosen
                               else "ambiguous_alias" if len(complete)>1
                               else "no_complete_same_identity_series")}
    return resolved

def classify_missing_entry(db, ticker, identity, entry):
    """Aggregate only; another quote is a research lead, not an assumed fill."""
    aliases=db.execute("""
        SELECT count(*) FROM execution_prices WHERE id=? AND date=? AND ticker<>?
        """,[identity,entry,ticker]).fetchone()[0]
    if aliases:
        return "one_same_identity_alias_has_quote" if aliases==1 else "multiple_same_identity_alias_quotes"
    rows=db.execute("""
        SELECT count(*),count(*) FILTER (WHERE isfinite(try_cast(closeadj AS DOUBLE))
            AND try_cast(closeadj AS DOUBLE)>0)
        FROM stocks WHERE ticker=? AND date=?
        """,[ticker,entry]).fetchone()
    count,valid=rows
    if count>1:
        return "multiple_original_quote_rows"
    if valid:
        return "original_quote_blocked_by_identity_or_lifecycle"
    if count:
        return "invalid_original_adjusted_quote"
    return "no_original_archive_quote"


def compare_month_end(db, holdings, signal_end, holding_end):
    """Check exact month-end pairs only; a terminal quote is not settlement."""
    if not signal_end or not holding_end or signal_end >= holding_end:
        return {}
    out={}
    for ticker, row in resolve_execution(db, holdings, signal_end, holding_end).items():
        if row["ticker"] is None:
            continue
        ret=row["exit"]/row["entry"]-1
        if math.isfinite(ret) and -1 <= ret <= 2:
            out[ticker]={"archive_ticker":row["ticker"],"start":signal_end,
                         "end":holding_end,"adjusted_return":ret}
    return out

def action_leads(db, ticker, identity, entry, exit):
    """Find dated events on the selected symbol; not proof of terms or a fill."""
    return [{"date":day,"action":code} for day,code in db.execute("""
      SELECT DISTINCT a.date,lower(trim(a.action))
      FROM actions a JOIN execution_identity i ON trim(a.ticker)=i.ticker
      WHERE i.ticker=? AND i.id=?
        AND try_cast(a.date AS DATE) BETWEEN try_cast(? AS DATE) AND try_cast(? AS DATE)
        AND lower(trim(a.action)) IN ('acquisitioncash','acquisitionstock','acquisitionelectcash','acquisitionelectstock',
          'acquisitionby','mergerto','delisted','regulatorydelisting','bankruptcyliquidation',
          'tickerfrom','tickerto','exchangeto')
      ORDER BY 1,2
    """,[ticker,identity,entry,exit]).fetchall()]

def reviewed_closings(db):
    # Audited public USD-only common-share terms. Original archive identity,
    # date window, entry and matching cash action still have to pass.
    deals = {
        "UST": ("0000811669","2009-01-05","2009-01-06",69.50,
                "https://www.sec.gov/Archives/edgar/data/811669/000134100409000040/form8k.htm",
                ("2009-01-20",)), # NYSE Form 25 accession 0000876661-09-000050
        "PER": ("0000894253","2009-11-03","2009-11-03",30.00,
                "https://www.sec.gov/Archives/edgar/data/894253/000095012309056987/d69889e8vk.htm",
                ("2009-11-04","2009-11-16")), # NYSE halted the next open; no terminal quote used
        "SIAL": ("0000090185","2015-11-17","2015-11-18",140.00,
                 "https://www.sec.gov/Archives/edgar/data/90185/000009018515000153/exhibita.htm",
                 ("2015-11-18",)), # Completed merger; last session & closing day kept separate
        "K": ("0000055067","2025-12-10","2025-12-11",83.50,
              "https://www.sec.gov/Archives/edgar/data/55067/000119312525315130/d90636d8k.htm",
              ("2025-12-22",)),  # NYSE Form 25 accession 0000876661-25-000958
        "JNPR": ("0001043604","2025-07-01","2025-07-02",40.00,
                 "https://www.sec.gov/Archives/edgar/data/1043604/000119312525154400/d912160d8k.htm",
                 ("2025-07-14",)),  # NYSE Form 25 accession 0000876661-25-000489
        "TIF": ("0000098246","2021-01-06","2021-01-07",131.50,
                "https://www.sec.gov/Archives/edgar/data/98246/000119312521004213/d301758d8k.htm",
                ("2021-01-18",)),  # NYSE Form 25 accession 0000876661-21-000016
        "WBC": ("0001390844","2020-05-28","2020-05-29",136.50,
                "https://www.sec.gov/Archives/edgar/data/1390844/000119312520155112/d928343d8k.htm",
                ("2020-06-09",)),  # NYSE Form 25 accession 0000876661-20-000455
    }
    # Listed common shares were suspended at or before market open, as
    # confirmed in Item 3.01. These three cash settlements can therefore
    # replace the scheduled sale on that same session, but never earlier.
    at_open = {
        "VVC": ("0001096385","2019-01-31","2019-02-01",72.00,
                "https://www.sec.gov/Archives/edgar/data/1096385/000119312519025987/d699426d8k.htm",
                ("2019-02-12",)),  # NYSE Form 25 0000876661-19-000086
        "VAL": ("0000102741","2017-05-31","2017-06-01",113.00,
                "https://www.sec.gov/Archives/edgar/data/102741/000119312517191056/d383000d8k.htm",
                ("2017-06-12",)),  # NYSE Form 25 0000876661-17-000287
        "TE": ("0000350563","2016-06-30","2016-07-01",27.55,
               "https://www.sec.gov/Archives/edgar/data/350563/000119312516639262/d210786d8k.htm",
               ("2016-07-12",)),  # NYSE Form 25 0000876661-16-001067
    }
    # Legacy NYSE AWK (not the current listing). Closing release specifies a
    # separate unconditional stub dividend, record at the last trade.
    at_open["AWK"]=("0000318819","2003-01-09","2003-01-10",46.00,
        "https://www.sec.gov/Archives/edgar/data/318819/000089375003000013/exh99_1.txt",
        ("2003-01-10",))
    # Nasdaq alerts ECA2020-64 and ECA2020-73 independently give the actual
    # last trading sessions and distinguish them from the formal suspension.
    deals["CY"]=("0000791915","2020-04-15","2020-04-16",23.85,
        "https://www.sec.gov/Archives/edgar/data/791915/000110465920047540/tm2015973d1_8k.htm",
        ("2020-04-17",))
    deals["MLNX"]=("0001356104","2020-04-24","2020-04-27",125.00,
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581020000052/form8-kmellanoxclosing.htm",
        ("2020-04-28",))
    # NYSE Form 25 exhibit 0000876661-18-000681 confirms before-open closing.
    at_open["MON"]=("0001110783","2018-06-06","2018-06-07",128.00,
        "https://www.sec.gov/Archives/edgar/data/1110783/000119312518188226/d587681d8k.htm",
        ("2018-06-18",))
    at_open["PHLY"]=("0000909109","2008-11-28","2008-12-01",61.50,
        "https://www.sec.gov/Archives/edgar/data/909109/000089322008003112/w71812exv99w1.htm",
        ("2008-12-01",))  # issuer confirmed pre-open cessation; Nasdaq Form 25
    # UVN listed Class A; NYSE Form 25 and issuer release confirm pre-open cessation.
    # https://www.sec.gov/Archives/edgar/data/1017008/000087666107000326/primary_doc.xml
    at_open["UVN"]=("0001017008","2007-03-28","2007-03-29",36.25,
        "https://www.sec.gov/Archives/edgar/data/1017008/000119312507074568/dex991.htm",
        ("2007-03-29",))
    # OCC information memo 47060 confirms consummation BEFORE the May 29
    # 2020 open, with $136.50 net cash per common share. SEC Form 4
    # accession 0001104659-20-067711 independently corroborates conversion.
    # https://infomemo.theocc.com/infomemos?number=47060
    # https://www.sec.gov/Archives/edgar/data/1390844/000110465920067711/tm2021234d1_4.xml
    at_open["WBC"]=deals["WBC"]
    deals.update(at_open)
    # The exact final market close is not asserted for these cases. Use the
    # original raw entry and the final cash claim only, with documented dates
    # bounding identity/event metadata; no same-day exit assumption.
    raw_only = {
        "PER", "BMET", "UB", "CHAP", "UVN", "AQNT",
        "HF",   # tender completed Oct 24; remaining common shares converted Oct 25
        "UDI",  # legal close dated June 24; NYSE Form 25 filed June 29
        "KCI",  # Nov 4 trading and closing; Form 25 filed Nov 8
        "SFG",  # share conversion March 7; Form 25 filed March 8
        "VSEA", # formal suspension Nov 10; independent trade history ends Nov 9
    }
    deals["HF"]=("0000046738","2001-10-24","2001-10-25",53.75,
        "https://www.sec.gov/Archives/edgar/data/46738/000090951801500430/a11-13_8k.txt",
        ("2001-10-24","2001-10-25"))
    # Cash terms: SEC agreement 0000950133-05-000910 (section 2.01).
    # BAE Systems audited 2005 annual report independently dates closing.
    deals["UDI"]=("0001051719","2005-06-24","2005-06-24",75.00,
        "https://www.sec.gov/Archives/edgar/data/1051719/000095015705000518/posam.htm",
        ("2005-06-24","2005-06-29"))
    deals["SFG"]=("0001079577","2016-03-07","2016-03-07",115.00,
        "https://www.sec.gov/Archives/edgar/data/1079577/000119312516495246/d149553d8k.htm",
        ("2016-03-08",))
    deals["VSEA"]=("0001079023","2011-11-09","2011-11-10",63.00,
        "https://www.sec.gov/Archives/edgar/data/1079023/000119312511315504/d257437d8k.htm",
        ("2011-11-10",))
    deals["KCI"]=("0000831967","2011-11-04","2011-11-04",68.50,
        "https://www.sec.gov/Archives/edgar/data/831967/000119312511306866/d254921d8k.htm",
        ("2011-11-08",))
    # Date and consideration are documented; raw-entry mode makes no use of
    # a terminal close. BMET's issuer confirmed same-day market cessation.
    deals["BMET"]=("0000351346","2007-09-25","2007-09-25",46.00,
        "https://www.sec.gov/Archives/edgar/data/351346/000090342307000915/biomet8k_0925.htm",
        ("2007-09-25",))
    # NYSE symbol was UB (UNBC is the issuer's abbreviation), Form 25 Nov 5.
    deals["UB"]=("0001011659","2008-11-03","2008-11-04",73.50,
        "https://www.sec.gov/Archives/edgar/data/1011659/000119312508224100/d8k.htm",
        ("2008-11-05",))
    # Do not confuse Chaparral Steel with the much later reused CHAP symbol.
    deals["CHAP"]=("0001319048","2007-09-14","2007-09-14",86.00,
        "https://www.sec.gov/Archives/edgar/data/1203748/000090956707001188/o37752exv99w1.htm",
        ("2007-09-14",))
    # Issuer and acquirer filings confirm cash-only common conversion Aug 10.
    # Nasdaq Form 25 0001354457-07-000241 filed Aug 10. Use the exact
    # original entry quote and cash-action corroboration, never an Aug 10 close.
    deals["AQNT"]=("0001071806","2007-08-10","2007-08-10",66.50,
        "https://www.sec.gov/Archives/edgar/data/1071806/000089102007000238/v32899e8vk.htm",
        ("2007-08-10",))
    if "secfilings" not in {r[0] for r in db.execute("DESCRIBE tickers").fetchall()}:
        return {}
    out={}
    for ticker,(cik,last,close,amount,filing,admin_dates) in deals.items():
        dates=tuple(map(datetime.date.fromisoformat,(last,close,*admin_dates)))
        rows=db.execute("""SELECT DISTINCT i.ticker,i.id,m.secfilings FROM execution_identity i
            JOIN tickers m ON trim(m.ticker)=i.ticker AND trim(m.permaticker)=i.id
            WHERE i.last_date IN (SELECT unnest(?))
            AND starts_with(i.ticker,?) AND lower(m."table") IN ('stocks','sep','sharadar/sep')""",
            [list(dates),ticker]).fetchall()
        # Vendor may suffix a recycled public ticker with a number. Still
        # require the independently checked CIK, lifecycle and one share class.
        candidates={(alias,id) for alias,id,url in rows
                    if re.fullmatch(re.escape(ticker)+r"[0-9]*",alias) and cik_from_sec_url(url)==cik}
        ids={id for _,id in candidates}
        if len(ids)!=1:
            continue
        for alias,identity in candidates:
            if any(cik_from_sec_url(url)!=cik for name,id,url in rows if name==alias and id==identity):
                continue
            out[alias]=ReviewedClosing(alias,identity,dates[0],dates[1],amount,filing,dates[2:],
                effective_before_open=ticker in at_open,public_ticker=ticker,
                # Acquirer confirmed the conditional June 8 dividend was not paid:
                # https://investors.sherwin-williams.com/press-releases/press-release-details/2017/SHERWIN-WILLIAMS-COMPLETES-ACQUISITION-OF-VALSPAR---CREATES-THE-GLOBAL-LEADER-IN-PAINT-AND-COATINGS/default.aspx
                cancelled_dividend=(datetime.date(2017,5,30),.37) if ticker=="VAL" else None,
                use_raw_entry_only=ticker in raw_only,
                # Issuer's 8-K and the independent acquirer 13D match the
                # common share, cash amount and Nov 4 closing. The issuer's
                # 10-K reported no Q4 distribution. Apply only to the Nov 3
                # final regular close if it is the actual replay entry.
                independent_cash_evidence=(datetime.date(2008,11,3),
                    "https://www.sec.gov/Archives/edgar/data/67088/000119312508224164/dsc13da.htm",
                    "https://www.sec.gov/Archives/edgar/data/1011659/000104746909002314/a2191119z10-k.htm")
                    if ticker=="UB" else (datetime.date(2017,5,31),
                    "https://www.sec.gov/Archives/edgar/data/89800/000119312517191042/d408065d8k.htm",
                    VAL_CANCELLED_DIVIDEND_RELEASE) if ticker=="VAL" else None,
                terminal_dividend=(datetime.date(2003,1,9),.2153333,datetime.date(2003,1,25),datetime.date(2003,1,2))
                    if ticker=="AWK" else None,
                # TECO SEC quarterly report confirms a separate stub dividend.
                # Until the exact entitlement per original share is reconciled,
                # the $27.55 merger consideration alone is incomplete.
                review_hold_reason="stub_dividend_not_reconciled" if ticker=="TE" else None)
    return out

def reviewed_cash_gate(db, t, identity, terms, entry, exit):
    """Safe reason codes only; no archive observations leave the replay."""
    if terms.review_hold_reason:
        return terms.review_hold_reason
    if identity!=terms.identity:
        return "different_share_class"
    a,b=map(datetime.date.fromisoformat,(entry,exit))
    last_is_valid=(a<=terms.last_trade<terms.effective or
                   terms.use_raw_entry_only and a<terms.last_trade==terms.effective)
    if not (last_is_valid and
            (terms.effective<b or terms.effective==b and terms.effective_before_open)):
        return "not_in_original_holding_window"
    raw_branch = terms.use_raw_entry_only or terms.cancelled_dividend is not None or terms.terminal_dividend is not None
    if not raw_branch:
        raw_branch = db.execute("SELECT last_date FROM execution_identity WHERE ticker=? AND id=? AND first_date<=?",
            [t,identity,a]).fetchall()!=[(terms.last_trade,)]
    if raw_branch:
        _, reason = reviewed_cash_raw_result(db, a, b, t, terms)
        return reason or "raw_cash_verified"
    rows=db.execute("""SELECT try_cast(date AS DATE),try_cast(closeadj AS DOUBLE),
        try_cast(closeunadj AS DOUBLE) FROM stocks
        WHERE ticker=? AND try_cast(date AS DATE) IN (?,?)""",[t,a,terms.last_trade]).fetchall()
    quotes={day:(p,q) for day,p,q in rows}
    if len(quotes)!=len(rows) or set(quotes)!={a,terms.last_trade}:
        return "missing_or_duplicate_required_quotes"
    if not all(positive(p) and math.isfinite(p) for p in
        (quotes[a][0],*quotes[terms.last_trade])):
        return "invalid_required_quote"
    actions=db.execute("""SELECT try_cast(date AS DATE), lower(trim(action)),try_cast(value AS DOUBLE)
        FROM actions WHERE trim(ticker)=? AND try_cast(date AS DATE) BETWEEN ? AND ?""",
        [t,terms.last_trade,b]).fetchall()
    cash=[(day,v) for day,code,v in actions if code=="acquisitioncash"]
    if len(cash)!=1:
        return "cash_action_count_mismatch"
    if cash[0][0]!=terms.last_trade:
        return "cash_action_last_trade_mismatch"
    if cash[0][1] is None or not math.isclose(cash[0][1],terms.amount_usd,rel_tol=0,abs_tol=.0001):
        return "cash_amount_mismatch"
    actions=non_cash_action_pairs(actions,terms)
    blocking_action_types={code for _,code,_ in actions if code not in CASH_EVENTS}
    if blocking_action_types:
        # Explicit documented event codes only, never vendor values/dates.
        # Labels are action types, never company notes, values, dates or rows.
        codes=sorted({code if re.fullmatch(r"[a-z][a-z_]{2,35}",code or "")
                      else "unclassified" for code in blocking_action_types})
        return "other_same_window_action:"+",".join(codes)
    return "return_out_of_bounds_or_unverified"

def exposure_by_strategy(legs, known):
    sleeves={}
    for strategy, holdings in legs.items():
        missing=sum(h["weight"] for h in holdings if h["ticker"] not in known)
        contribution=sum(h["weight"]*known[h["ticker"]] for h in holdings if h["ticker"] in known)
        sleeves[strategy]=(contribution,missing)
    for strategy, members in (("dual",("value","lowvol")),("triple",("value","momentum","lowvol"))):
        sleeves[strategy]=tuple(sum(sleeves[m][i] for m in members)/len(members) for i in (0,1))
    return sleeves

def missing_sensitivity(rows, expected, keys):
    """Fixed-weight what-if outcomes, never used by the formal execution path."""
    note="Hypothetical missing-position returns, not realized backtest returns, confidence limits or a recommendation. Gross, no trading costs."
    if [r["month"] for r in rows]!=expected:
        return {"state":"incomplete","availableMonths":len(rows),"expectedMonths":len(expected),"note":note}
    result={}
    for scenario in (-1.,-.2,0.,.2,1.):
        series=[{"month":r["month"],"returns":{k:base+weight*scenario
                 for k,(base,weight) in r["exposure"].items()}} for r in rows]
        result[str(scenario)]={k:{metric:v for metric,v in stat.items() if metric in ("cagr","maxDrawdown")}
                              for k,stat in metrics(series,keys).items()}
    exposure={}
    for k in keys:
        values=[r["exposure"][k][1] for r in rows]
        affected=[w for w in values if w>1e-12]
        exposure[k]={"monthsAffected":len(affected),"meanWeightInAffectedMonths":statistics.mean(affected) if affected else 0.,
                     "maxWeightInAnyMonth":max(values,default=0.)}
    return {"state":"scenario_only","months":len(rows),"exposure":exposure,"scenarios":result,"note":note}

AUTHOR_METRICS={
    "value":{"cagr":.156,"annualVol":.251,"maxDrawdown":-.63,"sharpe":.64},
    "momentum":{"cagr":.137,"annualVol":.300,"maxDrawdown":-.70,"sharpe":.52},
    "lowvol":{"cagr":.107,"annualVol":.105,"maxDrawdown":-.26,"sharpe":.84},
    "dual":{"cagr":.139,"annualVol":.157,"maxDrawdown":-.45,"sharpe":.79},
    "triple":{"cagr":.147,"annualVol":.175,"maxDrawdown":-.51,"sharpe":.77},
    "SPY":{"cagr":.084,"annualVol":.152,"maxDrawdown":-.51,"sharpe":.49},
}

def holding_bounds(signal,month,following,first,last,month_end_study=False):
    """Research month-return labels versus first-session live execution."""
    if month_end_study:
        return last.get(signal),last.get(month)
    return first.get(month),first.get(following)

def author_comparison(accepted, expected, sensitivity, keys, rf):
    """Do not compare a stitched set of observed months to the full period."""
    full=all(m in accepted for m in expected)
    zero=sensitivity.get("scenarios",{}).get("0.0",{})
    output={}
    measured=metrics([accepted[m] for m in expected],keys,rf) if full else {}
    for key in keys:
        source=AUTHOR_METRICS[key]
        actual={k:measured[key][k] for k in source} if full else None
        scenario=zero.get(key)
        output[key]={"author":source,"measured":actual,
                     "measuredDifference":{k:actual[k]-v if actual[k] is not None else None
                                           for k,v in source.items()} if actual else None,
                     "zeroMissingReturnScenario":scenario,
                     "scenarioDifference":{k:scenario[k]-source[k] for k in scenario if k in source} if scenario else None}
    return {"source":"03 Momentum handbook table 6-2, 2000-07 to 2026-06, gross monthly returns",
            "fullPeriodObserved":full,"observedMonths":len(accepted),"legs":output}

def main():
    author_last_trade="--author-last-trade" in sys.argv[3:]
    month_end_study="--month-end-study" in sys.argv[3:] or author_last_trade
    root=pathlib.Path(sys.argv[1]);restore(root/"joined.enc",root/"joined.parquet")
    db=duckdb.connect();db.execute("SET memory_limit='3GB'");db.execute("SET threads=2")
    spill=str(root/"spill").replace("'","''");db.execute(f"SET temp_directory='{spill}'")
    p=str(root/"joined.parquet").replace("'","''")
    db.execute(f"CREATE VIEW joined AS SELECT * FROM read_parquet('{p}')")
    for table in ("stocks","funds","tickers","actions"):attach(db,root,table)
    # Actual first-session closes, with next month's first session as exit.
    # This explicit convention is a research assumption, not proof of author execution.
    cal=dict(db.execute("SELECT substr(date,1,7),min(date) FROM funds WHERE ticker='SPY' GROUP BY 1").fetchall())
    month_ends=dict(db.execute("SELECT substr(date,1,7),max(date) FROM funds WHERE ticker='SPY' GROUP BY 1").fetchall())
    db.execute("""CREATE TEMP TABLE execution_days AS
        SELECT min(date) AS d FROM funds WHERE ticker='SPY' GROUP BY substr(date,1,7)
        UNION SELECT max(date) AS d FROM funds WHERE ticker='SPY' GROUP BY substr(date,1,7)""")
    prepare_execution_identity(db)
    reviewed=reviewed_closings(db)
    settled=[]
    terminal_research=[]
    terminal_gates=collections.Counter()
    cash_gates=collections.Counter()
    no_market_entry_count=0
    sensitivity_rows=[]
    db.execute("CREATE TEMP TABLE benchmark AS SELECT date,try_cast(closeadj AS DOUBLE) AS p FROM funds WHERE ticker='SPY'")
    history={(t,monthindex(m)):num(v) for t,m,v in db.execute("SELECT ticker,month,adj FROM joined").fetchall()}
    # The joined feature export starts in December 1999. The first 2000
    # signal needs 1999 month-end prices; recover those from the same raw archive.
    warm=db.execute("""WITH ends AS (
        SELECT substr(date,1,7) AS m,max(date) AS d FROM funds
        WHERE ticker='SPY' AND date BETWEEN '1998-01-01' AND '1999-11-30' GROUP BY 1
      ) SELECT s.ticker,e.m,try_cast(s.closeadj AS DOUBLE)
      FROM stocks s JOIN ends e ON s.date=e.d
      QUALIFY count(*) OVER(PARTITION BY s.ticker,e.m)=1""").fetchall()
    for t,m,v in warm:
        v=num(v)
        if positive(v):history[t,monthindex(m)]=v
    keys=["value","momentum","lowvol","dual","triple","SPY"]
    result=[];gaps=[];selection_count=0;missing_detail=collections.Counter(); anomaly_records=[]; alias_resolutions=[]
    diagnostic_counts=collections.Counter()
    missing_entry_gates=collections.Counter()
    dates=db.execute("SELECT DISTINCT month,date FROM joined WHERE month BETWEEN '2000-06' AND '2026-05' ORDER BY month").fetchall()
    def ym(i):return f"{i//12:04d}-{i%12+1:02d}"
    for signal,asof in dates:
        idx=monthindex(signal);month=ym(idx+1);following=ym(idx+2)
        a,b=holding_bounds(signal,month,following,cal,month_ends,month_end_study)
        if not a or not b or a>=b:
            gaps.append({"month":month,"reason":"execution_calendar"});continue
        cur=db.execute("SELECT * FROM joined WHERE month=?",[signal]);cols=[d[0] for d in cur.description]
        try:legs=select([dict(zip(cols,r)) for r in cur.fetchall()],history,asof)
        except ValueError as e:
            gaps.append({"month":month,"reason":"selection_"+str(e)});continue
        selection_count+=1
        holdings={}
        conflict=False
        for rows in legs.values():
            for h in rows:
                t,id=h["ticker"],str(h["permaticker"]).strip()
                if t in holdings and holdings[t]!=id:conflict=True
                holdings[t]=id
        if conflict:
            gaps.append({"month":month,"reason":"conflicting_selected_identity"});continue
        tickers=sorted(holdings)
        executions=resolve_execution(db,holdings,a,b)
        missing=[t for t in tickers if executions[t]["ticker"] is None]
        validated_cash={}
        for t in missing:
            if author_last_trade:
                terminal,reason=author_last_trade_return(db,t,holdings[t],a,b)
                terminal_gates[reason]+=1
                if terminal is not None:
                    alias,last,ret=terminal
                    validated_cash[t]=ret  # research-mode returns only; no settlement claim
                    terminal_research.append({"month":month,"ticker":t,"archive_ticker":alias,"entry_date":a,
                        "last_trading_date":last,"scheduled_exit_date":b,"permaticker":holdings[t]})
                continue
            terms=reviewed.get(t)
            label_is_kellanova=any(h["ticker"]==t and "kellanova" in str(h.get("name") or "").lower()
                                  for leg in legs.values() for h in leg)
            if not terms:
                if t in {"K","JNPR","TIF","WBC","VVC","VAL","TE","SIAL","PER","UST"} or label_is_kellanova:
                    cash_gates["ticker_alias_or_cik_mapping_not_unique"]+=1
                continue
            if not positive(executions[t]["entry"]) or positive(executions[t]["exit"]):
                gate="original_entry_missing" if not positive(executions[t]["entry"]) else "original_exit_already_present"
                observed_entry=datetime.date.fromisoformat(a)
                if (gate=="original_entry_missing" and terms.identity==holdings[t]
                    and (terms.effective<observed_entry or
                         terms.effective==observed_entry and terms.effective_before_open)):
                    # A live exchange fill cannot exist after verified conversion.
                    # Statistics only; do not silently replace entry with cash.
                    gate="original_entry_after_common_share_termination"
                    no_market_entry_count+=1
                cash_gates[f"{terms.public_ticker or t}:{gate}"]+=1
                continue
            value=check_cash_exit(db,datetime.date.fromisoformat(a),datetime.date.fromisoformat(b),
                                  t,holdings[t],terms)
            if value is None:
                gate=reviewed_cash_gate(db,t,holdings[t],terms,a,b)
                cash_gates[f"{terms.public_ticker or t}:{gate}"]+=1
            else:
                validated_cash[t]=value
                settled.append({"ticker":terms.public_ticker or t,"month":month,"entry_date":a,
                    "scheduled_exit_date":b,"closing_date":terms.effective.isoformat(),
                    "filing":terms.completion_filing})
        missing=[t for t in missing if t not in validated_cash]
        for t in tickers:
            ex=executions[t]
            if ex["reason"]=="verified_alias":
                alias_resolutions.append({"month":month,"ticker":t,"permaticker":holdings[t],
                   "archive_ticker":ex["ticker"],"entry_date":a,"exit_date":b,
                   "method":"same share class, both dates on one adjusted source series"})
        # Only actual accepted trade quotes plus independently reviewed cash enter known returns.
        known={t:(validated_cash[t] if t in validated_cash else executions[t]["exit"]/executions[t]["entry"]-1)
               for t in tickers if t not in missing}
        spy_pair=dict(db.execute("SELECT date,p FROM benchmark WHERE date IN (?,?)",[a,b]).fetchall())
        if (all(math.isfinite(v) and -1<=v<=2 for v in known.values())
            and positive(spy_pair.get(a)) and positive(spy_pair.get(b))):
            exposure=exposure_by_strategy(legs,known)
            exposure["SPY"]=(spy_pair[b]/spy_pair[a]-1,0.)
            sensitivity_rows.append({"month":month,"exposure":exposure})
        if missing:
            alternate=compare_month_end(db,{t:holdings[t] for t in missing},
                                        month_ends.get(signal),month_ends.get(month))
            for t in missing:
                events=action_leads(db,t,holdings[t],a,b)
                diagnostic_counts["audited"]+=1
                diagnostic_counts["completeMonthEndPairs"]+=int(t in alternate)
                diagnostic_counts["anyActionLead"]+=int(bool(events))
                diagnostic_counts["acquisitionLead"]+=int(any(e["action"].startswith("acquisition") for e in events))
                diagnostic_counts["monthEndPairAndActionLead"]+=int(t in alternate and bool(events))
                entry=positive(executions[t]["entry"]);exit=positive(executions[t]["exit"])
                if not entry:
                    missing_entry_gates[classify_missing_entry(db,t,holdings[t],a)]+=1
                missing_detail["entry_and_exit" if not entry and not exit else "entry_only" if not entry else "exit_only"]+=1
                identities=[{"permaticker":h.get("permaticker"),"name":h.get("name"),"leg":leg} for leg,holdings in legs.items() for h in holdings if h["ticker"]==t]
                nearby=db.execute("SELECT date,try_cast(closeadj AS DOUBLE) FROM stocks WHERE ticker=? AND date BETWEEN ? AND ? ORDER BY date",[t,(datetime.date.fromisoformat(a)-datetime.timedelta(days=14)).isoformat(),(datetime.date.fromisoformat(b)+datetime.timedelta(days=14)).isoformat()]).fetchall()
                anomaly_records.append({"month":month,"ticker":t,"identities":identities,"entry_date":a,"exit_date":b,"entry_present":entry,"exit_present":exit,"identity_reason":executions[t]["reason"],"nearby_prices":nearby,"monthEndComparison":alternate.get(t),"actionLeads":events})
            gaps.append({"month":month,"reason":"missing_execution_or_delisting_return","count":len(missing)});continue
        rets={t:(validated_cash[t] if t in validated_cash else executions[t]["exit"]/executions[t]["entry"]-1) for t in tickers}
        if any(not math.isfinite(v) or v>2 or v<-1 for v in rets.values()):
            gaps.append({"month":month,"reason":"extreme_month_return_requires_validation"});continue
        spy=dict(db.execute("SELECT date,p FROM benchmark WHERE date IN (?,?)",[a,b]).fetchall())
        if not positive(spy.get(a)) or not positive(spy.get(b)):
            gaps.append({"month":month,"reason":"benchmark_missing"});continue
        r={k:sum(h["weight"]*rets[h["ticker"]] for h in v) for k,v in legs.items()}
        r["dual"]=(r["value"]+r["lowvol"])/2;r["triple"]=(r["value"]+r["momentum"]+r["lowvol"])/3;r["SPY"]=spy[b]/spy[a]-1
        result.append({"month":month,"returns":r})
    db.close()
    expected=[ym(i) for i in range(monthindex("2000-07"),monthindex("2026-06")+1)]
    rf,rf_status=monthly_rf(expected)
    rf_status.update(source=RF_URL,vintage="September 2026 release / August 2026 cut",
                     convention="monthly portfolio minus same-label one-month T-bill return; annualized by sqrt(12)")
    accepted={x["month"]:x for x in result}
    prefix=[]
    for m in expected:
        if m not in accepted:break
        prefix.append(accepted[m])
    # Independent contiguous segments are useful for diagnosis, never stitch
    # across missing months or represent a selected segment as the full period.
    segments=[];segment=[]
    for m in expected:
        if m in accepted:segment.append(accepted[m])
        elif segment:segments.append(segment);segment=[]
    if segment:segments.append(segment)
    longest=max(segments,key=len,default=[])
    diagnostic={}
    if longest:
        stats=metrics(longest,keys,rf)
        diagnostic={"start":longest[0]["month"],"end":longest[-1]["month"],"months":len(longest),
                    "metrics":{k:{n:v for n,v in x.items() if n!="curve"} for k,x in stats.items()},
                    "warning":"Longest available contiguous segment, selected by coverage, not the 26-year result."}
    # A gap is not a zero return. Only the contiguous prefix may have full-start statistics.
    out={"version":1,"stage":"preliminary_historical_replay","source":"Sharadar","start":expected[0],"end":expected[-1],
      "expectedMonths":len(expected),"selectedMonths":selection_count,"validMonths":len(accepted),"contiguousMonths":len(prefix),
      "fullReplayVerified":False,"executionConvention":("signal month-end adjusted close to holding month-end adjusted close (research return convention, not actual fills)" if month_end_study else "first trading session adjusted close to next first session adjusted close"),
      "warnings":["Current metadata; primary share class, historical exchange and financial versions not certified.","Delisting/absence or extreme return blocks affected months; no fabricated or skipped-month compounding.","Sharpe needs contiguous replay and complete official monthly RF. Segment Sharpe is diagnostic only; excludes costs."],
      "riskFreeSharpeInputs":rf_status,"fullPeriodSharpePublished":False,
      "gapReasons":dict(collections.Counter(x["reason"] for x in gaps)),
      "missingExecutionDetail":dict(missing_detail),"longestSegmentDiagnostic":diagnostic,
      "missingEntryDiagnostics":{**dict(missing_entry_gates),
        "verifiedNoTradableShareAtOriginalEntry":no_market_entry_count},
      "alternativeDiagnostics":{**{k:diagnostic_counts[k] for k in ("audited","completeMonthEndPairs","anyActionLead","acquisitionLead","monthEndPairAndActionLead")},
          "method":"Same selected holdings at exact market month ends; no inferred terminal prices or settlement. Action records are leads only. Neither is counted as an execution repair."},
      "missingReturnSensitivity":missing_sensitivity(sensitivity_rows,expected,keys),
      "verifiedCashCases":settled,"cashValidationGates":dict(cash_gates), "verifiedAliasPairs":len(alias_resolutions),"aliasResolutions":alias_resolutions,"anomalyRecords":anomaly_records,"allGaps":gaps,"firstGaps":gaps[:15],"metrics":metrics(prefix,keys,rf) if prefix else {}}
    out["authorComparison"]=author_comparison(accepted,expected,out["missingReturnSensitivity"],keys,rf)
    if author_last_trade:
        out["executionConvention"]="author research: same-series adjusted month-end closes; delisted stocks only through verified last trading price; not executable settlement"
        out["authorTerminalPriceResearch"]={"source":"Factor Investing Introduction, printed p.32; Momentum Factor Handbook, printed p.20 and chapter 5/6 reconciliation",
            "acceptedTerminalCases":len(terminal_research),"monthsWithTerminalCases":len({x["month"] for x in terminal_research}),"gateCounts":dict(terminal_gates),
            "completeResearchReturns":len(accepted)==len(expected) and len(prefix)==len(expected),"actualExecutionVerified":False}
        out["privateTerminalResearchRecords"]=terminal_research
    f=root/"backtest.json";f.write_text(json.dumps(out,allow_nan=False));encrypt_output(f,pathlib.Path(sys.argv[2]));f.unlink()
    print(json.dumps({k:v for k,v in out.items() if k not in ("metrics","firstGaps","warnings","aliasResolutions","anomalyRecords","allGaps","privateTerminalResearchRecords")}),flush=True)
if __name__=="__main__":
    try:main()
    except Exception as e:
        frames=traceback.extract_tb(e.__traceback__)
        print(json.dumps({"state":"failed","error_type":type(e).__name__,
                          "locations":[[pathlib.Path(f.filename).name,f.lineno] for f in frames[-5:]]}),flush=True)
        sys.exit(1)
