import unittest

import duckdb

from sharadar_factor_replay import action_leads, author_comparison, compare_month_end, holding_bounds, monthindex, prepare_execution_identity, resolve_execution, select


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

    def test_selection_retains_identity_through_execution(self):
        rows=[]
        history={}
        m=monthindex("2000-06")
        for i in range(110):
            t=f"T{i:03d}"
            rows.append(dict(ticker=t,permaticker=str(i+1),name=t,marketcap=1e9+i*1e6,
                category="Domestic Common Stock",exchange="NYSE",n20=20,
                average_dollar_volume20=6e6,quarter_profit=1,ttm_profit=4,
                quarter_filing="2000-05-15",ttm_filing="2000-05-15",raw_daily_vol252=.3,
                return_count252=200,extreme_returns252=0,zero_returns252=0,
                momentum_12_1_unchecked=.1,pe=15,pb=1,ps=2,evebitda=3,
                famaindustry=t))
            history.update({(t,j):10 for j in range(m-12,m)})
            self.meta(t,str(i+1))
            self.both(t)
        legs=select(rows,history,"2000-06-30")
        for holdings in legs.values():
            self.assertEqual(len(holdings),10)
            self.assertAlmostEqual(sum(h["weight"] for h in holdings),1.)
            self.assertTrue(all(h["permaticker"] and h["name"]==h["ticker"] for h in holdings))
        holdings={h["ticker"]:h["permaticker"] for leg in legs.values() for h in leg}
        prepare_execution_identity(self.db)
        ex=resolve_execution(self.db,holdings,self.a,self.b)
        self.assertEqual(set(ex),set(holdings))
        self.assertTrue(all(x["reason"]=="exact_series" for x in ex.values()))

    def test_author_month_end_convention_separate_from_execution(self):
        first={"2000-07":"2000-07-03","2000-08":"2000-08-01"}
        last={"2000-06":"2000-06-30","2000-07":"2000-07-31"}
        self.assertEqual(holding_bounds("2000-06","2000-07","2000-08",first,last,True),
                         ("2000-06-30","2000-07-31"))
        self.assertEqual(holding_bounds("2000-06","2000-07","2000-08",first,last),
                         ("2000-07-03","2000-08-01"))

    def test_author_comparison_withholds_incomplete_history(self):
        result=author_comparison({},["2000-07"],{"scenarios":{"0.0":{"triple":{"cagr":.135,"maxDrawdown":-.53}}}},["triple"],None)
        self.assertFalse(result["fullPeriodObserved"])
        self.assertIsNone(result["legs"]["triple"]["measured"])
        self.assertAlmostEqual(result["legs"]["triple"]["scenarioDifference"]["cagr"],-.012)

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

    def test_month_end_comparison_requires_both_exact_dates(self):
        self.meta("ORIGINAL","1",end="2000-07-04")
        self.both("ORIGINAL")
        prepare_execution_identity(self.db)
        self.assertEqual(compare_month_end(self.db,{"ORIGINAL":"1"},self.a,self.b),{})
        self.db.execute("UPDATE tickers SET lastpricedate='2001-01-01'")
        self.db.execute("DROP TABLE execution_identity; DROP TABLE execution_prices")
        prepare_execution_identity(self.db)
        self.assertEqual(set(compare_month_end(self.db,{"ORIGINAL":"1"},self.a,self.b)),{"ORIGINAL"})
        self.assertEqual(compare_month_end(self.db,{"ORIGINAL":"1"},self.a,"2000-08-02"),{})

    def test_action_lead_rejects_wrong_identity_or_outside_period(self):
        self.meta("ORIGINAL","1")
        self.db.execute("CREATE TABLE actions (ticker VARCHAR,date VARCHAR,action VARCHAR)")
        self.db.execute("""INSERT INTO actions VALUES ('ORIGINAL','2000-07-15','acquisitioncash'),
            ('ORIGINAL','2000-08-02','acquisitionstock'),('OTHER','2000-07-15','acquisitioncash')""")
        prepare_execution_identity(self.db)
        self.assertEqual(action_leads(self.db,"ORIGINAL","1",self.a,self.b),
                         [{"date":"2000-07-15","action":"acquisitioncash"}])
        self.assertEqual(action_leads(self.db,"ORIGINAL","2",self.a,self.b),[])

    def test_ambiguous_alias_pairs(self):
        for ticker in ("ALIAS", "ALIAS2"):
            self.meta(ticker, "1")
            self.both(ticker)
        self.assertEqual(self.resolve()["reason"], "ambiguous_alias")


if __name__ == "__main__":
    unittest.main()
