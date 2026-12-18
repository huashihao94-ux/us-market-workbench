import unittest,sqlite3,json
import numpy as np
import pandas as pd
from etf_author_windows import clean_a,daily_metrics,weekly_price,us_metrics,classify_a,a_build,us_build,persist
from etf_us_classification import classify
class AuthorRules(unittest.TestCase):
    def test_a_tail(self):
        self.assertEqual(clean_a([100,101,np.nan,110,111]),(3,1,0))
        self.assertEqual(clean_a([100,101,160,161]),(2,0,1))
        self.assertEqual(clean_a([100,101,np.nan])[0],3)
    def test_a_classification(self):
        self.assertEqual(classify_a({"extname":"创业板半导体ETF"}),"A股行业主题")
        self.assertEqual(classify_a({"extname":"港股红利ETF"}),"港股股票")
        self.assertEqual(classify_a({"extname":"黄金股ETF"}),"A股行业主题")
    def test_a_window_and_missing_liquidity(self):
        db=sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE daily(m,t,d,close,amount,factor,PRIMARY KEY(m,t,d)); CREATE TABLE catalog(m,t,info); CREATE TABLE calendar(m,d); CREATE TABLE etf_batch_dates(m,d);""")
        days=pd.bdate_range("2021-01-04","2025-12-31")
        prices=100*np.cumprod(1+np.tile([.01,-.008],len(days)//2+1)[:len(days)])
        for t in ["512890.SH","510300.SH","X.SH"]:
            db.execute("INSERT INTO catalog VALUES(?,?,?)",("A",t,json.dumps({"extname":"红利ETF","list_date":"20210104"})))
            for i,(d,v) in enumerate(zip(days,prices)):
                if t=="X.SH" and i==100:continue
                db.execute("INSERT INTO daily VALUES(?,?,?,?,?,?)",("A",t,d.strftime("%Y%m%d"),v,None if i%2 else 1e7,1))
        db.executemany("INSERT INTO calendar VALUES(?,?)",[("A",d.strftime("%Y%m%d")) for d in days]);db.execute("INSERT INTO etf_batch_dates VALUES('A','20251231')")
        pack,status=a_build(db)
        self.assertTrue(status["windowDataReady"])
        self.assertEqual(status["windowProducts"]["3"],3)
        self.assertEqual(pack["etfs"]["X.SH"]["averageAmount"],.1)
        self.assertEqual(pack["etfs"]["X.SH"]["s0"],101)
        self.assertAlmostEqual(pack["etfs"]["X.SH"]["metrics"]["3"][1],1)
        self.assertTrue(persist(db,"A",pack,status)["privatePackWritten"])
    def test_us_week(self):
        d=pd.to_datetime(["2024-01-05","2024-01-08","2024-01-09"])
        w=weekly_price(pd.Series([100,102,101],index=d))
        self.assertEqual(w.index[-1],pd.Timestamp("2024-01-12"));self.assertAlmostEqual(w.pct_change().iloc[-1],.01)
    def test_us_97(self):
        d=pd.bdate_range("2021-01-01","2026-01-01")
        v=pd.Series(100*np.cumprod(1+np.tile([.01,-.008],len(d)//2+1)[:len(d)]),index=d)
        b=weekly_price(v).pct_change(fill_method=None);cash=b*.2; t=pd.Timestamp("2023-01-01")
        x=v.copy();indices=x.loc[t:].index; x.loc[indices[20:35]]=np.nan
        self.assertIsNotNone(us_metrics(x,weekly_price(x).pct_change(fill_method=None),b,cash,t,3,pd.NaT)[0])
        x.loc[indices[100:130]]=np.nan
        self.assertEqual(us_metrics(x,weekly_price(x).pct_change(fill_method=None),b,cash,t,3,pd.NaT)[1],"coverage")
    def test_us_real_pack(self):
        db=sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE daily(t,d,close,amount,adj_close); CREATE TABLE catalog(t,listed,info); CREATE TABLE author_turnover(t,d,amount); CREATE TABLE author_turnover_checks(t,day);""")
        dates=pd.bdate_range("2014-01-01","2025-12-31")
        for j,t in enumerate(["SPY","BIL","AGG","QQQ"]):
            r=np.sin(np.arange(len(dates))/9)*(.008 if t!="BIL" else .00001)+(.0001+j*.00002)
            prices=100*np.cumprod(1+r)
            db.execute("INSERT INTO catalog VALUES(?,?,?)",(t,"2014-01-01",json.dumps({"enname":t+" Equity ETF"})))
            db.executemany("INSERT INTO daily VALUES(?,?,?,?,?)",[(t,str(d.date()),v,10000000,v) for v,d in zip(prices,dates)])
            db.execute("INSERT INTO author_turnover VALUES(?,?,?)",(t,"2025-12-31",10000000))
            db.execute("INSERT INTO author_turnover_checks VALUES(?,?)",(t,"2025-12-31"))
        pack,status=us_build(db);self.assertTrue(status["windowDataReady"]);self.assertIn("5",pack["etfs"]["SPY"]["metrics"]);self.assertIn("10",pack["etfs"]["QQQ"]["metrics"]);self.assertNotIn("BIL",pack["etfs"])
        self.assertTrue(persist(db,"US",pack,status)["privatePackWritten"])
    def test_us_classification(self):
        self.assertEqual(classify("QQQ","anything"),"美股宽基与风格")
        self.assertEqual(classify("DUMMY","Global X Bitcoin ETF"),"加密货币")
        self.assertEqual(classify("BOXX","anything"),"现金类")
if __name__=="__main__":unittest.main()
