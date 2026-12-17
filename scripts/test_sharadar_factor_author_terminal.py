import datetime as dt
import unittest
import duckdb
from sharadar_factor_replay import author_last_trade_return

class AuthorTerminalPrice(unittest.TestCase):
    def setUp(self):
        self.db=duckdb.connect()
        self.db.execute("CREATE TABLE execution_identity(ticker VARCHAR,id VARCHAR,first_date DATE,last_date DATE)")
        self.db.execute('CREATE TABLE tickers(ticker VARCHAR,permaticker VARCHAR,"table" VARCHAR)')
        self.db.execute("CREATE TABLE stocks(ticker VARCHAR,date VARCHAR,closeadj DOUBLE)")
        self.db.execute("CREATE TABLE actions(ticker VARCHAR,date VARCHAR,action VARCHAR)")
        self.db.execute("INSERT INTO execution_identity VALUES ('OLD','1','2000-01-01','2001-01-12')")
        self.db.execute("INSERT INTO tickers VALUES ('OLD','1','SEP')")
        self.db.execute("INSERT INTO stocks VALUES ('OLD','2000-12-29',100),('OLD','2001-01-12',105)")
        self.db.execute("INSERT INTO actions VALUES ('OLD','2001-01-12','acquisitioncash')")
    def tearDown(self):self.db.close()
    def ret(self):
        return author_last_trade_return(self.db,'OLD','1','2000-12-29','2001-01-31')
    def test_verified_final_adjusted_price(self):
        value,reason=self.ret()
        self.assertEqual(value[:2],('OLD','2001-01-12'))
        self.assertAlmostEqual(value[2],.05)
        self.assertEqual(reason,'verified_original_terminal_quote')
    def test_missing_event_is_not_delisting(self):
        self.db.execute("DELETE FROM actions")
        self.assertIsNone(self.ret()[0])
    def test_alias_continues_trading(self):
        self.db.execute("INSERT INTO tickers VALUES ('NEW','1','SEP')")
        self.db.execute("INSERT INTO stocks VALUES ('NEW','2001-01-20',106)")
        self.assertIsNone(self.ret()[0])
    def test_duplicate_terminal_quote_is_not_valid(self):
        self.db.execute("INSERT INTO stocks VALUES ('OLD','2001-01-12',105)")
        self.assertIsNone(self.ret()[0])
    def test_missing_entry_not_fabricated(self):
        self.db.execute("DELETE FROM stocks WHERE date='2000-12-29'")
        self.assertIsNone(self.ret()[0])
    def test_last_quote_is_not_an_assumed_fill(self):
        self.db.execute("UPDATE execution_identity SET last_date='2001-02-01'")
        self.assertIsNone(self.ret()[0])
    def test_same_day_entry_and_last_trade(self):
        self.db.execute("UPDATE execution_identity SET last_date='2000-12-29'")
        self.db.execute("DELETE FROM stocks WHERE date='2001-01-12'")
        v,reason=self.ret()
        self.assertEqual(v[2],0.0)
    def test_other_share_class_not_used(self):
        self.db.execute("UPDATE execution_identity SET id='2'")
        self.assertIsNone(self.ret()[0])
