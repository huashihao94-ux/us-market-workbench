from io import BytesIO
from zipfile import ZipFile
import math
import unittest

from sharadar_factor_replay import metrics, parse_monthly_rf

def archive(s):
    f=BytesIO()
    with ZipFile(f,"w") as z:z.writestr("official.csv",s)
    return f.getvalue()

class TestFrenchMonthlyRF(unittest.TestCase):
    def test_percent_and_annual_section(self):
        csv="about\n,Mkt-RF,SMB,HML,RF\n200007,1,2,3,0.50\n200008,1,2,3,-0.10\n\n Annual Factors\n, Mkt-RF, SMB, HML, RF\n2000,1,2,3,4\n"
        self.assertEqual(parse_monthly_rf(archive(csv)),{"2000-07":.005,"2000-08":-.001})
        with self.assertRaises(ValueError):
            parse_monthly_rf(archive(csv.replace("200008","200007")))
    def test_standardization_and_missing_or_noncontiguous(self):
        rows=[{"month":"2000-07","returns":{"triple":.02}},{"month":"2000-08","returns":{"triple":.04}}]
        self.assertAlmostEqual(metrics(rows,["triple"],{"2000-07":.01,"2000-08":.01})["triple"]["sharpe"],math.sqrt(24))
        self.assertIsNone(metrics(rows,["triple"],{"2000-07":.01})["triple"]["sharpe"])
        rows[1]["month"]="2000-09"
        self.assertIsNone(metrics(rows,["triple"],{"2000-07":.01,"2000-09":.01})["triple"]["sharpe"])
