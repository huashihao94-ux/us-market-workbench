import unittest
import numpy as np
import pandas as pd
from smallcap_v2_factors import *
from smallcap_v2_financials import versions, financial_features, dividend_yield
from smallcap_v2_account import *

class V2Tests(unittest.TestCase):
    def test_market(self):
        f=split_market(pd.DataFrame(dict(code=[str(i).zfill(3) for i in range(150)],MC=range(1,151))))
        self.assertEqual((f.size_group=="micro").sum(),2)
        self.assertEqual((f.size_group=="small").sum(),73)
    def test_missing_caps_excluded_from_market_percentiles_and_explanatory_returns(self):
        valid=pd.DataFrame(dict(code=[str(i).zfill(3) for i in range(100)],MC=range(1,101),industry="A"))
        missing=pd.DataFrame(dict(code=["x"+str(i) for i in range(20)],MC=np.nan,industry="A"))
        expected=split_market(valid)
        actual=split_market(pd.concat([valid,missing],ignore_index=True))
        self.assertEqual((actual.size_group=="missing_cap").sum(),20)
        self.assertEqual(set(actual.loc[actual.size_group=="small","code"]),set(expected.loc[expected.size_group=="small","code"]))
        returns=pd.Series(0.01,index=valid.code)
        returns=pd.concat([returns,pd.Series(1.,index=missing.code)])
        mkt,smb,ind=explanation(actual,returns)
        self.assertAlmostEqual(mkt,.01)
        self.assertAlmostEqual(smb,0.)
        self.assertFalse(set(missing.code)&set(ind.index))
    def test_rank_and_joint_exclusion(self):
        f=pd.DataFrame({k:np.arange(1.,31.) for k in REQUIRED})
        f["code"]=[str(i).zfill(3) for i in range(30)]
        f["MC"]=np.arange(1.,31.)
        f["industry"]="A"
        f["BADsync"]=False
        f.loc[[0,10],"BADsync"]=True
        f["Lraw"]=np.nan
        f["Jraw"]=np.nan
        c,s,a=candidate_scores(f)
        self.assertEqual(a,dict(complete=30,badMomentum=6,badSync=2,overlap=1,candidates=23))
        self.assertAlmostEqual(c.loc[6,"D"],7/30)
        self.assertEqual(c.loc[6,"L"],.5)
        self.assertEqual(c.loc[6,"S"],1)
        self.assertEqual(len(select(c,FALLBACK)),20)
    def test_v2_every_nested_rank_layer(self):
        # Guide pp. 8-9 require outer percentile after each component-rank mean.
        # Discordant inputs distinguish nested ranks from raw means.
        f=pd.DataFrame({k:[1.,2.,3.,4.,5.] for k in REQUIRED})
        f["code"]=list("ABCDE")
        f["MC"]=[10.,20.,30.,40.,50.]
        f["industry"]="A"
        f["BADsync"]=False
        f["Lraw"]=np.nan
        f["Jraw"]=np.nan
        f["V2"]=[5.,1.,4.,2.,3.]
        f["V3"]=[2.,5.,1.,4.,3.]
        f["Q2"]=[3.,5.,1.,4.,2.]
        f["Q3"]=[2.,4.,5.,1.,3.]
        f["G2"]=[5.,1.,3.,2.,4.]
        _,ranked,_=candidate_scores(f)
        v=f[["V1","V2","V3"]].rank(pct=True).mean(axis=1)
        q=f[["Q1","Q2","Q3"]].rank(pct=True).mean(axis=1)
        g=f[["G1","G2"]].rank(pct=True).mean(axis=1)
        self.assertFalse(np.allclose(v,v.rank(pct=True)))
        np.testing.assert_allclose(ranked.V,v.rank(pct=True))
        np.testing.assert_allclose(ranked.Q,q.rank(pct=True))
        np.testing.assert_allclose(ranked.G,g.rank(pct=True))
        np.testing.assert_allclose(ranked.H,((q.rank(pct=True)+g.rank(pct=True))/2).rank(pct=True))

    def test_lowvol(self):
        f=pd.DataFrame({"a":np.arange(252)/10000,"b":np.nan})
        self.assertAlmostEqual(low_vol(f)["a"],-f.a.std()*np.sqrt(252))
        self.assertTrue(np.isnan(low_vol(f)["b"]))
    def test_weights(self):
        idx=pd.period_range("2025-01",periods=12,freq="M")
        x=pd.DataFrame(np.tile([.1,.2,.3,.4,.5],(12,1)),index=idx,columns=FIVE)
        w,a=dynamic_weights(x,"2025-12")
        self.assertAlmostEqual(w[-1],1)
        self.assertAlmostEqual(a["objective"],.5)
        w,a=dynamic_weights(x.iloc[1:],"2025-12")
        np.testing.assert_allclose(w,FALLBACK)
        self.assertTrue(a["fallback"])
    def test_residual(self):
        rng=np.random.default_rng(11)
        f=pd.DataFrame(rng.normal(size=(36,3)),columns=["MKT","SMB","IND"],index=pd.period_range("2023-01",periods=36,freq="M"))
        f["R"]=.02+.3*f.MKT+.2*f.SMB
        f["IND"]=np.nan
        self.assertAlmostEqual(residual_momentum(f,"2025-12"),0,places=10)
    def test_v2_valid_monthly_returns_and_ic(self):
        from smallcap_v2_2024_minimal_research import valid_daily_returns, research_ic_labels
        prices=pd.DataFrame({"ipo":[np.nan,10.,11.,np.nan,12.1],
                             "old":[10.,20.,22.,np.nan,24.2],
                             "empty":[np.nan]*5},
                            index=["20240102","20240103","20240104","20240105","20240108"])
        daily=valid_daily_returns(prices)
        self.assertTrue(np.isnan(daily.loc["20240103","ipo"]))
        self.assertTrue(np.isnan(daily.loc["20240105","old"]))
        self.assertAlmostEqual(daily.loc["20240108","old"],.1)
        monthly=monthly_returns(daily)
        self.assertAlmostEqual(monthly.iloc[0]["ipo"],.21)
        self.assertAlmostEqual(monthly.iloc[0]["old"],1.42)
        self.assertTrue(np.isnan(monthly.iloc[0]["empty"]))
        labels=research_ic_labels(daily,"20240103","20240108",["ipo","old","empty","delisted"],
                                  {"delisted":{"20240108"}})
        self.assertAlmostEqual(labels["ipo"],.21)
        self.assertAlmostEqual(labels["old"],.21)
        self.assertTrue(np.isnan(labels["empty"]))
        self.assertEqual(labels["delisted"],-1.)
        labels=research_ic_labels(daily,"20240103","20240108",["empty"],{"empty":{"20240103"}})
        self.assertTrue(np.isnan(labels["empty"]))
    def test_raw_code_pair_before_canonicalization(self):
        import json
        from smallcap_v2_2024_minimal_research import ALIASES, paired_market_rows, canonical_rows
        old,new=next(iter(ALIASES.items()))
        day="20241129"
        def row(c,**kw):return dict(ts_code=c,trade_date=day,**kw)
        p=json.dumps([row(old,close=10),row(new,close=20)])
        a=json.dumps([row(old,adj_factor=2),row(new,adj_factor=3)])
        q,f=paired_market_rows(p,a,day)
        self.assertEqual((q[0]["ts_code"],q[0]["close"],f[0]["adj_factor"]),(new,20,3))
        q,f=paired_market_rows(p,json.dumps([row(old,adj_factor=2)]),day)
        self.assertEqual((q[0]["close"],f[0]["adj_factor"]),(10,2))
        q,f=paired_market_rows(json.dumps([row(old,close=10)]),json.dumps([row(new,adj_factor=3)]),day)
        self.assertEqual(q[0]["ts_code"],new)
        self.assertEqual(f,[])
        self.assertEqual(canonical_rows([row(old,total_mv=1),row(new,total_mv=2)],day)[0]["total_mv"],2)
        with self.assertRaises(ValueError):
            paired_market_rows(json.dumps([row(old,close=10),row(old,close=11)]),a,day)

    def test_versions(self):
        x=pd.DataFrame(dict(period=["20250930"]*4,ann_date=["20251020","20251020","20251101","20251201"],f_ann_date=["20251020","20251020","20251101","20251201"],NI=[1,2,3,4]))
        p=pd.Period("2025Q3")
        self.assertTrue(np.isnan(versions(x,"20251201")[p]["NI"]))
        self.assertEqual(versions(x,"20251201",latest=True)[p]["NI"],3)
    def test_exposure(self):
        r=np.array([-1.,1.]*30)
        r=r/r.std(ddof=1)*.25/np.sqrt(252)
        self.assertEqual(target_exposure(r)[0],.6)
        self.assertEqual(target_exposure(r[:59])[0],1)
    def test_trade(self):
        self.assertEqual(direction(11,10,11,9,None,True,False,True,"20260102"),(False,True))
        self.assertEqual(direction(9,10,11,9,None,True,False,True,"20260102"),(True,False))
        self.assertEqual(direction(10,10,11,9,None,True,False,True,"20160104"),(False,False))
    def test_initial_halt_preserves_order_and_uses_last_valid_basis(self):
        import sqlite3,json
        import smallcap_v2_halt_fixed_roster as engine
        market,execution=sqlite3.connect(":memory:"),sqlite3.connect(":memory:")
        for db in (market,execution):
            db.execute("CREATE TABLE source_data(endpoint TEXT,query_key TEXT,raw TEXT,rows INTEGER)")
        def put(db,ep,d,rows):
            rows=[dict(ts_code="A",trade_date=d,**r) for r in rows]
            db.execute("INSERT INTO source_data VALUES(?,?,?,?)",(ep,d,json.dumps(rows),len(rows)))
        dates=["20131230","20131231","20140102","20140103"]
        for day in dates:
            quote= [{"close":10.,"pre_close":10.,"vol":1.}] if day==dates[0] else ([{"close":10.5,"pre_close":10.,"vol":1.}] if day==dates[-1] else [])
            put(market,"daily",day,quote)
            put(market,"adj_factor",day,[{"adj_factor":2.}])
            if day>=dates[2]:
                put(execution,"stk_limit",day,[{"up_limit":11.,"down_limit":9.}])
                put(execution,"suspend_d",day,[{"suspend_type":"S","suspend_timing":""}] if day==dates[2] else [])
        self.assertEqual(engine.seed_initial_basis(market,dates[1],{"A"}),{"A":20.})
        prior=engine.SIGNAL
        try:
            engine.SIGNAL=dates[1]
            sessions,block=engine.sessions_for_signals(market,execution,[dates[2:]], [Signal(dates[1],dates[2],("A",))],{},reviewed=True,strict_initial_basis=True)
        finally:
            engine.SIGNAL=prior
        self.assertIsNone(block)
        self.assertEqual(sessions[1].marks["A"],Mark(1.,False,False))
        self.assertAlmostEqual(sessions[2].marks["A"].gross_return,1.05)
        self.assertTrue(sessions[2].marks["A"].can_buy)
        codes=tuple(str(i) for i in range(19))+("A",)
        marks={k:Mark(1.,True,True) for k in codes if k!="A"}
        m,f,r=replay_both([Session(dates[1],{}),Session(dates[2],dict(marks,A=sessions[1].marks["A"])),Session(dates[3],dict(marks,A=sessions[2].marks["A"]))],[Signal(dates[1],dates[2],codes)])
        self.assertNotIn("A",f[1]["holdings"])
        self.assertGreater(f[1]["buyOrders"]["A"],0)
        self.assertGreater(f[2]["holdings"]["A"],0)

    def test_prior_archive_basis_and_listing_interval(self):
        import sqlite3,json
        from smallcap_v2_2024_minimal_research import panel
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE raw_source_data(endpoint TEXT,query_key TEXT,raw TEXT,rows INTEGER)")
        a,b="600001.SH","600002.SH"
        def put(ep,d,rows):
            db.execute("INSERT INTO raw_source_data VALUES(?,?,?,?)",(ep,d,json.dumps(rows),len(rows)))
        for d,p in (("20140102",11.),("20140103",12.)):
            put("daily",d,[dict(ts_code=a,trade_date=d,close=p,vol=1.),dict(ts_code=b,trade_date=d,close=100.,vol=1.)])
            put("adj_factor",d,[dict(ts_code=a,trade_date=d,adj_factor=1.),dict(ts_code=b,trade_date=d,adj_factor=1.)])
            put("daily_basic",d,[])
        meta={"listing":[dict(ts_code=a,list_date="20000101",delist_date=None),
                         dict(ts_code=b,list_date="20140201",delist_date=None)],"industryIntervals":{}}
        seed={"windowStart":"20140101","caps":{a:["20131231",123.]},
              "basis":{a:["20131231",10.,"20000101"]},"bseSeen":{}}
        members,_,_,daily=panel(db,meta,"20140101","20140103",seed=seed)
        self.assertAlmostEqual(daily.loc["20140102",a],.1)
        self.assertAlmostEqual(daily.loc["20140103",a],12/11-1)
        self.assertNotIn(b,daily.columns)
        self.assertEqual(members("20140103").iloc[0].MC,123.)

    def test_dividend_zero_requires_issuer_evidence(self):
        import sqlite3,json
        from smallcap_v2_offline_audit import archived_dividend_smoke
        market,div=sqlite3.connect(":memory:"),sqlite3.connect(":memory:")
        for db in (market,div):db.execute("CREATE TABLE source_data(endpoint TEXT,query_key TEXT,raw TEXT,rows INTEGER)")
        div.execute("CREATE TABLE failed_partitions(endpoint TEXT,query_key TEXT)")
        signal=pd.Timestamp("20141231").date()
        a,b="600001.SH","600002.SH"
        market.execute("INSERT INTO source_data VALUES(?,?,?,?)",("daily_basic","20141231",json.dumps([{"ts_code":a,"total_mv":1.},{"ts_code":b,"total_mv":1.}]),2))
        div.executemany("INSERT INTO source_data VALUES(?,?,?,?)",[("dividend",d,"[]",0) for d in pd.date_range("20140101","20141231").strftime("%Y%m%d")])
        result=archived_dividend_smoke(market,div,caps={a:100.,b:100.},signal=signal,certified_no_event={a})
        self.assertEqual(result,{a:0.})
        div.execute("INSERT INTO failed_partitions VALUES(?,?)",("dividend","20140701"))
        self.assertEqual(archived_dividend_smoke(market,div,caps={a:100.,b:100.},signal=signal,certified_no_event={a}),{})

    def test_author_baseline_dividend_optional_dates_and_conflicts(self):
        import sqlite3,json
        from smallcap_v2_offline_audit import archived_dividend_smoke
        market,div=sqlite3.connect(":memory:"),sqlite3.connect(":memory:")
        for db in (market,div):db.execute("CREATE TABLE source_data(endpoint TEXT,query_key TEXT,raw TEXT,rows INTEGER)")
        div.execute("CREATE TABLE failed_partitions(endpoint TEXT,query_key TEXT)")
        signal=pd.Timestamp("20141231").date()
        code="600001.SH"
        market.execute("INSERT INTO source_data VALUES(?,?,?,?)",("daily_basic","20141231",json.dumps([{"ts_code":code,"total_mv":1.}]),1))
        div.executemany("INSERT INTO source_data VALUES(?,?,?,?)",[("dividend",d,"[]",0) for d in pd.date_range("20140101","20141231").strftime("%Y%m%d")])
        event=dict(ts_code=code,end_date="20131231",ex_date="20140701",imp_ann_date="20140601",record_date=None,pay_date=None,cash_div_tax=.1,base_share=1,div_proc="实施")
        def put(rows):
            div.execute("UPDATE source_data SET raw=?,rows=? WHERE query_key='20140701'",(json.dumps(rows),len(rows)))
        def result(baseline=True):
            return archived_dividend_smoke(market,div,caps={code:10000.},signal=signal,author_baseline=baseline)
        put([event])
        self.assertAlmostEqual(result()[code],.1)
        self.assertNotIn(code,result(False))
        put([event,dict(event,record_date="20140630",pay_date="20140702")])
        self.assertAlmostEqual(result()[code],.1)
        put([event,dict(event,imp_ann_date=None)])
        self.assertNotIn(code,result())
        put([event,dict(event,cash_div_tax=.2,base_share=.5)])
        self.assertNotIn(code,result())
        put([dict(event,record_date="20140629"),dict(event,record_date="20140630")])
        self.assertNotIn(code,result())

    def test_dual(self):
        codes=tuple(str(i) for i in range(20))
        days=["20251231","20260102","20260105"]
        sessions=[Session(d,{c:Mark(1.,True,True) for c in codes}) for d in days]
        m,f,r=replay_both(sessions,[Signal(days[0],days[1],codes)])
        self.assertEqual(m[0]["officialTarget"],1)
        self.assertEqual(f,r)
        self.assertGreater(f[1]["pendingBuy"],0)
        self.assertLess(f[1]["nav"],1)

if __name__=="__main__": unittest.main()
