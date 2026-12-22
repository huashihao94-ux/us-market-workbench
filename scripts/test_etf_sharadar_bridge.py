import sqlite3, unittest
from etf_sharadar_bridge import build, matched_prices

class SourceBridgeTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.execute("CREATE TABLE daily(t,d,close,adj_close,PRIMARY KEY(t,d))")
        for t in ("SPY","BIL","AGG"):
            self.db.executemany("INSERT INTO daily VALUES(?,?,?,?)",[(t,"2020-01-02",10.,20.),(t,"2020-01-03",11.,22.)])
        self.db.commit()
    def rows(self):
        return [("2020-01-01",9.,9.,3,"N"),("2020-01-02",10.,10.,3,"N")]
    def test_primary_anchor(self):
        r=build(self.db,[(t,self.rows()) for t in ("SPY","BIL","AGG")],"example")
        self.assertEqual(r["primaryRows"],6)
        self.assertEqual(self.db.execute("SELECT relative_price FROM author_sharadar_daily WHERE t='SPY' AND d='2020-01-01'").fetchone()[0],.9)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM daily").fetchone()[0],6)
    def test_engine_view_source_precedence(self):
        from etf_author_windows import us_build
        import json
        self.db.executescript("CREATE TABLE catalog(t,listed,info); CREATE TABLE author_turnover(t,d,amount); CREATE TABLE author_turnover_checks(t,day);")
        for t in ("SPY","BIL","AGG"):
            self.db.execute("INSERT INTO catalog VALUES(?,?,?)",(t,"2010-01-01",json.dumps({"enname":t})))
        self.db.commit()
        build(self.db,[(t,self.rows()) for t in ("SPY","BIL","AGG")],"example")
        # The fixture is intentionally tiny; the existing >400-observation
        # requirement fails, but the selected source view must still be exact.
        with self.assertRaisesRegex(ValueError,"US_SPY_or_BIL"):
            us_build(self.db)
        self.assertEqual(self.db.execute("SELECT d,adj_close FROM author_price WHERE t='SPY' ORDER BY d").fetchall(),
                         [("2020-01-01",18.),("2020-01-02",20.),("2020-01-03",22.)])
    def test_identity_and_duplicates(self):
        self.assertEqual(matched_prices(self.db,"SPY",self.rows()+self.rows())[1],"duplicate_source_date")
        self.assertEqual(matched_prices(self.db,"SPY",[("2020-01-02",10.,10.,3,"Y")])[1],"identity_not_verified")
        self.assertEqual(matched_prices(self.db,"SPY",[("2020-01-02",12.,10.,3,"N")])[1],"raw_anchor_mismatch")
    def test_missing_benchmark_rollback(self):
        build(self.db,[(t,self.rows()) for t in ("SPY","BIL")],"old")
        with self.assertRaises(RuntimeError):build(self.db,[("SPY",self.rows())],"new")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM author_sharadar_daily").fetchone()[0],4)
if __name__=="__main__":unittest.main()
