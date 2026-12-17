"""Author-facing selection parity and narrow public closing regression tests."""
import datetime as dt
import unittest
from dataclasses import replace
import duckdb
from sharadar_factor_replay import select, metrics
from sharadar_factor_cash_exit import ReviewedClosing,check_cash_exit,VAL_CANCELLED_DIVIDEND_RELEASE

class AuthorQualityTest(unittest.TestCase):
    def test_missing_valuation_does_not_exclude_positive_available_multiple(self):
        rows=[]
        for i in range(120):
            r={"ticker":f"T{i:03}","permaticker":str(i),"name":f"Company {i}","category":"Domestic Common Stock","exchange":"NYSE",
               "marketcap":1e9+i*1e7,"n20":20,"average_dollar_volume20":1e7,"quarter_profit":1,"ttm_profit":1,
               "quarter_filing":"2000-05-01","ttm_filing":"2000-05-01","raw_daily_vol252":.02,
               "return_count252":252,"extreme_returns252":0,"momentum_12_1_unchecked":i/100,
               "zero_returns252":0,"famaindustry":str(i),"pe":10,"pb":2,"ps":3,"evebitda":5}
            if i==119:r.update(pe=.5,pb=None,ps=None,evebitda=None)
            rows.append(r)
        history={(r["ticker"],i):10. for r in rows for i in range(2000*12+5-12,2000*12+5)}
        legs=select(rows,history,"2000-06-30")
        self.assertIn("T119",{x["ticker"] for x in legs["value"]})
        for leg in legs.values():
            self.assertEqual(len(leg),10)
            self.assertAlmostEqual(sum(r["weight"] for r in leg),1.)
            self.assertLessEqual(max(r["weight"] for r in leg),.25+1e-12)
    def test_non_contiguous_series_cannot_report_sharpe(self):
        rows=[{"month":"2000-07","returns":{"x":.03}},{"month":"2000-09","returns":{"x":-.01}}]
        self.assertIsNone(metrics(rows,["x"],{"2000-07":.002,"2000-09":.002})["x"]["sharpe"])
    def test_cancelled_val_dividend_is_not_added_and_exact_share_entry_required(self):
        db=duckdb.connect()
        self.addCleanup(db.close)
        a=dt.date(2017,5,31);b=dt.date(2017,6,30);effective=dt.date(2017,6,1)
        terms=ReviewedClosing("V","123",a,effective,113.,
            "https://www.sec.gov/Archives/edgar/data/102741/000119312517191056/d383000d8k.htm",
            (dt.date(2017,6,12),),effective_before_open=True,public_ticker="VAL",
            cancelled_dividend=(dt.date(2017,5,30),.37),
            independent_cash_evidence=(a,"https://www.sec.gov/Archives/edgar/data/89800/000119312517191042/d408065d8k.htm",VAL_CANCELLED_DIVIDEND_RELEASE))
        db.execute("CREATE TABLE execution_identity(ticker VARCHAR,id VARCHAR,first_date DATE,last_date DATE)")
        db.execute("INSERT INTO execution_identity VALUES ('V','123','1990-01-01',?)",[a])
        db.execute("CREATE TABLE stocks(ticker VARCHAR,date DATE,closeadj DOUBLE,closeunadj DOUBLE)")
        db.execute("INSERT INTO stocks VALUES ('V',?,100,112)",[a])
        db.execute("CREATE TABLE actions(ticker VARCHAR,date DATE,action VARCHAR,value DOUBLE)")
        self.assertAlmostEqual(check_cash_exit(db,a,b,"V","123",terms),113/112-1)
        self.assertIsNone(check_cash_exit(db,a,b,"V","123",replace(terms,public_ticker="OTHER")))
        db.execute("INSERT INTO actions VALUES ('V',?,'acquisitionstock',.5)",[effective])
        self.assertIsNone(check_cash_exit(db,a,b,"V","123",terms))
