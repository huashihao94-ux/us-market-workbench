import datetime as dt
import unittest
from dataclasses import replace

import duckdb
from sharadar_factor_cash_exit import ReviewedClosing, check_cash_exit, reviewed_cash_raw_result
from sharadar_factor_replay import reviewed_closings, reviewed_cash_gate


class CashExitTest(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect()
        self.addCleanup(self.db.close)
        self.a, self.last, self.effective, self.b = map(
            dt.date.fromisoformat, ("2000-07-03","2000-07-27","2000-07-28","2000-08-01"))
        self.terms = ReviewedClosing("EX","1",self.last,self.effective,33,
            "https://www.sec.gov/Archives/edgar/data/1234/012345678900000001/close.htm")
        self.db.execute("CREATE TABLE execution_identity(ticker VARCHAR,id VARCHAR,first_date DATE,last_date DATE)")
        self.db.execute("INSERT INTO execution_identity VALUES ('EX','1','1999-01-01',?)",[self.last])
        self.db.execute("CREATE TABLE stocks(ticker VARCHAR,date DATE,closeadj FLOAT,closeunadj FLOAT)")
        self.db.execute("INSERT INTO stocks VALUES ('EX',?,10,20),('EX',?,15,30)",[self.a,self.last])
        self.db.execute("CREATE TABLE actions(ticker VARCHAR,date DATE,action VARCHAR,value DOUBLE)")
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'acquisitioncash',33)",[self.last])

    def resolve(self, terms):
        return check_cash_exit(self.db,self.a,self.b,"EX","1",terms)

    def test_translates_independently_reviewed_cash_to_adjusted_basis(self):
        self.assertAlmostEqual(self.resolve(self.terms), .65)

    def test_missing_or_wrong_evidence_never_counts(self):
        self.assertIsNone(self.resolve(None))
        self.assertIsNone(self.resolve(replace(self.terms,identity="2")))
        self.assertIsNone(self.resolve(replace(self.terms,amount_usd=34)))
        self.assertIsNone(self.resolve(replace(self.terms,effective=self.b)))

    def test_ambiguous_or_mixed_terms_never_count_as_cash(self):
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'acquisitionstock',0.5)",[self.last])
        self.assertIsNone(self.resolve(self.terms))

    def test_paired_ticker_metadata_cannot_hide_two_stock_legs_of_mixed_exit(self):
        self.db.executemany("INSERT INTO actions VALUES ('EX',?,?,?)",[
            (self.last, "tickerchangefrom", None),
            (self.last, "tickerchangeto", None),
            (self.last, "acquisitionstock", 0.2582),
            (self.last, "acquisitionstock", 0.1928),
        ])
        self.assertIsNone(self.resolve(self.terms))
        reviewed=replace(self.terms,confirmed_exchange_dates=(self.effective,),
                         use_raw_entry_only=True)
        self.assertEqual(reviewed_cash_raw_result(self.db,self.a,self.b,"EX",reviewed),
                         (None,"raw_other_window_action_unresolved"))
        self.assertIsNone(self.resolve(reviewed))

    def test_unexplained_missing_entry_not_inferred(self):
        self.db.execute("DELETE FROM stocks WHERE date=?",[self.a])
        self.assertIsNone(self.resolve(self.terms))

    def test_duplicate_or_conflicting_last_trade_not_used(self):
        self.db.execute("INSERT INTO stocks VALUES ('EX',?,15,30)",[self.last])
        self.assertIsNone(self.resolve(self.terms))

    def test_reviewed_raw_entry_fallback_does_not_use_terminal_close(self):
        reviewed=replace(self.terms,confirmed_exchange_dates=(self.effective,))
        self.db.execute("UPDATE execution_identity SET last_date=?",[self.effective])
        self.db.execute("DELETE FROM stocks WHERE date=?",[self.last])
        self.assertAlmostEqual(self.resolve(reviewed), .65)
        self.assertIsNone(self.resolve(self.terms))
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'dividend',1)",[self.last])
        self.assertIsNone(self.resolve(reviewed))

    def test_cash_settlement_on_scheduled_exit_requires_before_open_evidence(self):
        self.assertIsNone(check_cash_exit(self.db,self.a,self.effective,"EX","1",self.terms))
        proven=replace(self.terms,effective_before_open=True)
        self.assertAlmostEqual(check_cash_exit(self.db,self.a,self.effective,"EX","1",proven),.65)

    def test_recycled_ticker_binds_the_suffix_and_reviewed_cik_only(self):
        self.db.execute('CREATE TABLE tickers ("table" VARCHAR,ticker VARCHAR,permaticker VARCHAR,secfilings VARCHAR)')
        self.db.execute("INSERT INTO execution_identity VALUES ('VAL','10','2021-01-01','2026-06-01'),('VAL1','11','2000-01-01','2017-06-01')")
        self.db.execute("INSERT INTO tickers VALUES ('stocks','VAL','10','https://www.sec.gov/?CIK=9999'),('stocks','VAL1','11','https://www.sec.gov/?CIK=102741')")
        cases=reviewed_closings(self.db)
        self.assertNotIn("VAL",cases)
        self.assertEqual(cases["VAL1"].public_ticker,"VAL")

    def test_exact_cancelled_dividend_uses_raw_entry_and_is_not_added(self):
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'dividend',.37)",[self.last])
        self.db.execute("UPDATE stocks SET closeadj=13 WHERE date=?",[self.a])
        reviewed=replace(self.terms,confirmed_exchange_dates=(self.effective,),
                         cancelled_dividend=(self.last,.37))
        self.assertAlmostEqual(self.resolve(reviewed), .65)
        self.assertIsNone(self.resolve(replace(reviewed,cancelled_dividend=(self.last,.38))))

    def test_same_day_terminal_quote_is_not_used_and_entry_must_precede_closing(self):
        self.db.execute("UPDATE execution_identity SET last_date=?",[self.effective])
        self.db.execute("UPDATE actions SET date=?",[self.effective])
        reviewed=replace(self.terms,last_trade=self.effective,
                         confirmed_exchange_dates=(self.effective,),use_raw_entry_only=True)
        self.assertAlmostEqual(self.resolve(reviewed),.65)
        self.assertIsNone(self.resolve(replace(reviewed,use_raw_entry_only=False)))
        self.assertIsNone(check_cash_exit(self.db,self.effective,self.b,"EX","1",reviewed))

    def test_ticker_metadata_requires_pair_on_documented_date(self):
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'tickerchangefrom',NULL)",[self.last])
        self.assertIsNone(self.resolve(self.terms))
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'tickerchangeto',NULL)",[self.last])
        self.assertAlmostEqual(self.resolve(self.terms),.65)
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'tickerchangeto',NULL)",[self.last])
        self.assertIsNone(self.resolve(self.terms))

    def test_verified_terminal_dividend_replaces_adjusted_ratio_without_double_count(self):
        reviewed=replace(self.terms,confirmed_exchange_dates=(self.effective,),
                         terminal_dividend=(self.last,.25,self.effective,self.a))
        self.assertAlmostEqual(self.resolve(reviewed),33.25/20-1)
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'dividend',.25)",[self.last])
        self.assertAlmostEqual(self.resolve(reviewed),33.25/20-1)
        self.assertIsNone(self.resolve(replace(reviewed,terminal_dividend=(self.last,.25,self.b,self.a))))
        self.assertIsNone(check_cash_exit(self.db,self.last,self.b,"EX","1",reviewed))
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'dividend',.25)",[self.last])
        self.assertIsNone(self.resolve(reviewed))

    def test_raw_gate_reports_exact_blocker_without_requiring_a_final_quote(self):
        reviewed=replace(self.terms, confirmed_exchange_dates=(self.effective,), use_raw_entry_only=True)
        self.db.execute("DELETE FROM stocks WHERE date=?", [self.last])
        self.assertAlmostEqual(self.resolve(reviewed),.65)
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'distribution',.25)",[self.last])
        value,reason=reviewed_cash_raw_result(self.db,self.a,self.b,"EX",reviewed)
        self.assertIsNone(value)
        self.assertEqual(reason,"raw_other_window_action_unresolved")
        self.assertEqual(reviewed_cash_gate(self.db,"EX","1",reviewed,
                         self.a.isoformat(),self.b.isoformat()),reason)
        self.db.execute("DELETE FROM stocks WHERE date=?", [self.a])
        self.assertEqual(reviewed_cash_gate(self.db,"EX","1",reviewed,
                         self.a.isoformat(),self.b.isoformat()),"raw_entry_quote_invalid_or_non_unique")

    def test_raw_cash_action_failures_are_distinct_and_fail_closed(self):
        reviewed=replace(self.terms,confirmed_exchange_dates=(self.effective,),use_raw_entry_only=True)
        def gate():
            return reviewed_cash_gate(self.db,"EX","1",reviewed,self.a.isoformat(),self.b.isoformat())
        self.db.execute("DELETE FROM actions")
        self.assertEqual(gate(),"raw_cash_action_missing")
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'acquisitioncash',33)",[self.b])
        self.assertEqual(gate(),"raw_cash_action_outside_documented_dates")
        self.db.execute("UPDATE actions SET date=?,value=NULL",[self.last])
        self.assertEqual(gate(),"raw_cash_action_without_amount")
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'acquisitioncash',33)",[self.last])
        self.assertEqual(gate(),"raw_cash_action_non_unique")
        self.assertIsNone(self.resolve(reviewed))

    def test_exact_corroborated_official_closing_can_replace_absent_vendor_event(self):
        evidence=(self.last,
            "https://www.sec.gov/Archives/edgar/data/123/000000012300000001/form.htm",
            "https://www.sec.gov/Archives/edgar/data/456/000000045600000001/report.htm")
        reviewed=replace(self.terms,confirmed_exchange_dates=(self.effective,),
                         use_raw_entry_only=True,independent_cash_evidence=evidence)
        self.db.execute("UPDATE stocks SET closeunadj=20 WHERE date=?",[self.last])
        self.db.execute("DELETE FROM actions")
        self.assertAlmostEqual(check_cash_exit(self.db,self.last,self.b,"EX","1",reviewed),.65)
        self.assertIsNone(self.resolve(reviewed))
        self.db.execute("INSERT INTO actions VALUES ('EX',?,'acquisitioncash',34)",[self.effective])
        self.assertIsNone(check_cash_exit(self.db,self.last,self.b,"EX","1",reviewed))

    def test_public_stub_dividend_cannot_be_ignored_even_if_archive_lacks_it(self):
        self.assertIsNone(self.resolve(replace(self.terms,review_hold_reason="unresolved_distribution")))


if __name__ == "__main__":
    unittest.main()
