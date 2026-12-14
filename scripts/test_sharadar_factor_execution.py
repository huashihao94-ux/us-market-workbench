import unittest

import duckdb

from sharadar_factor_replay import prepare_execution_identity, resolve_execution


class ExecutionIdentityTest(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE tickers ("table" VARCHAR,ticker VARCHAR,permaticker VARCHAR,firstpricedate VARCHAR,lastpricedate VARCHAR)')
        self.db.execute('CREATE TABLE stocks (ticker VARCHAR,date VARCHAR,closeadj VARCHAR)')
        self.db.execute("CREATE TABLE execution_days AS SELECT unnest(['2000-07-03','2000-08-01']) AS d")
        self.a, self.b = "2000-07-03", "2000-08-01"

    def meta(self, ticker, id, start="1999-01-01", end="2001-01-01"):
        self.db.execute("INSERT INTO tickers VALUES ('stocks',?,?,?,?)", [ticker, id, start, end])

    def quote(self, ticker, d, price):
        self.db.execute("INSERT INTO stocks VALUES (?,?,?)", [ticker, d, price])

    def both(self, ticker):
        self.quote(ticker, self.a, "10")
        self.quote(ticker, self.b, "12")

    def resolve(self, t="ORIGINAL", id="1"):
        prepare_execution_identity(self.db)
        return resolve_execution(self.db, {t: id}, self.a, self.b)[t]

    def test_exact_series(self):
        self.meta("ORIGINAL", "1")
        self.both("ORIGINAL")
        self.assertEqual(self.resolve()["reason"], "exact_series")

    def test_same_id_alias_both_closes(self):
        self.meta("ORIGINAL", "1")
        self.meta("ALIAS", "1")
        self.both("ALIAS")
        r = self.resolve()
        self.assertEqual((r["ticker"], r["reason"], r["exit"]/r["entry"]), ("ALIAS", "verified_alias", 1.2))

    def test_recycled_symbol_not_borrowed(self):
        self.meta("ORIGINAL", "1")
        self.meta("ORIGINAL", "2")
        self.both("ORIGINAL")
        self.assertIsNone(self.resolve()["ticker"])

    def test_duplicate_quote_fails_closed(self):
        self.meta("ORIGINAL", "1")
        self.both("ORIGINAL")
        self.quote("ORIGINAL", self.b, "12")
        self.assertIsNone(self.resolve()["ticker"])

    def test_never_join_prices_across_alias_series(self):
        self.meta("ORIGINAL", "1")
        self.meta("ALIAS", "1")
        self.quote("ORIGINAL", self.a, "10")
        self.quote("ALIAS", self.b, "24")
        self.assertIsNone(self.resolve()["ticker"])

    def test_dated_boundary_blocks_stale_match(self):
        self.meta("ORIGINAL", "1", end="2000-07-04")
        self.both("ORIGINAL")
        self.assertIsNone(self.resolve()["ticker"])

    def test_ambiguous_alias_pairs(self):
        for ticker in ("ALIAS", "ALIAS2"):
            self.meta(ticker, "1")
            self.both(ticker)
        self.assertEqual(self.resolve()["reason"], "ambiguous_alias")


if __name__ == "__main__":
    unittest.main()
