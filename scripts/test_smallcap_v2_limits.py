import unittest,sqlite3,json
from smallcap_v2_jan2014_pilot import partition
from smallcap_v2_account import direction

class LimitTests(unittest.TestCase):
    def test_limits(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE source_data(endpoint,query_key,raw,rows)")
            rows=[dict(ts_code="X",trade_date="20240401",up_limit=u,down_limit=d) for u,d in [(11,9),(10.5,9.5),(None,-1)]]
            db.execute("INSERT INTO source_data VALUES('stk_limit','20240401',?,3)",[json.dumps(rows)])
            r=partition(db,"stk_limit","20240401")["X"]
            self.assertEqual((r["up_limit"],r["down_limit"]),(10.5,9.5))
    def test_one_missing_side(self):
        self.assertEqual(direction(11,10,None,9,None,True,False,True,"20240401"),(False,True))
        self.assertEqual(direction(9,10,11,None,None,True,False,True,"20240401"),(True,False))
    def test_missing_preclose_both_limits_known(self):
        self.assertEqual(direction(10,None,11,9,None,True,False,True,"20240401"),(True,True))
