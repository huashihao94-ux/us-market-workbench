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
    def test_dual(self):
        codes=tuple(str(i) for i in range(20))
        days=["20251231","20260102","20260105"]
        sessions=[Session(d,{c:Mark(1.,True,True) for c in codes}) for d in days]
        m,f,r=replay_both(sessions,[Signal(days[0],days[1],codes)])
        self.assertEqual(m[0]["officialTarget"],1)
        self.assertEqual(f,r)
        self.assertGreater(f[1]["pendingBuy"],0)
        self.assertLess(f[1]["nav"],1)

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


if __name__=="__main__": unittest.main()
