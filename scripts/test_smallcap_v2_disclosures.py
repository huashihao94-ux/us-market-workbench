import unittest
from collections import Counter
from datetime import date
import pandas as pd
from smallcap_v2_offline_audit import candidate
from smallcap_v2_financials import versions

class DisclosureRegression(unittest.TestCase):
    def test_actual_only_and_same_day_period(self):
        row=dict(ts_code="000001.SZ",end_date="20161231",report_type="1",
                 f_ann_date="20161231",ann_date=None,n_income_attr_p=1.)
        self.assertEqual(candidate("income_vip",row,"20161231",Counter())[1][0],date(2016,12,31))
        f=pd.DataFrame([dict(period="20161231",f_ann_date="20161231",ann_date=None,report_type="1",NI=1.)])
        self.assertEqual(versions(f,"20170131")[pd.Period("2016Q4")]["NI"],1.)
        self.assertFalse(versions(f,"20161231"))
        self.assertIsNone(candidate("income_vip",dict(row,f_ann_date=None),"20161231",Counter()))
    def test_empty_disclosure_blocks_fallback(self):
        from math import isnan
        row=dict(ts_code="000001.SZ",end_date="20161231",report_type="1",
                 f_ann_date="20170201",ann_date="20170201")
        self.assertIsNotNone(candidate("income_vip",row,"20161231",Counter()))
        f=pd.DataFrame([dict(period="20161231",ann_date=d,f_ann_date=d,report_type="1",NI=v)
                        for d,v in [("20170201",None),("20170301",2.),("20170401",None)]])
        q=pd.Period("2016Q4")
        self.assertTrue(isnan(versions(f,"20170501")[q]["NI"]))
        self.assertTrue(isnan(versions(f,"20170501",latest=True)[q]["NI"]))
