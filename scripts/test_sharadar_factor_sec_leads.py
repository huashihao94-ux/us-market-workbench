import datetime as dt
import unittest
from sharadar_factor_sec_leads import cik_from_sec_url, closing_filings


class FilingLeadTest(unittest.TestCase):
    def test_exact_sec_domain_only(self):
        self.assertEqual(cik_from_sec_url("https://www.sec.gov/cgi-bin/browse-edgar?CIK=12345"), "0000012345")
        self.assertEqual(cik_from_sec_url("https://www.sec.gov/Archives/edgar/data/12345/"), "0000012345")
        self.assertIsNone(cik_from_sec_url("https://evil.example/cgi-bin/browse-edgar?CIK=12345"))
        self.assertIsNone(cik_from_sec_url("https://www.sec.gov/?CIK=12345&CIK=6789"))

    def test_only_completed_transaction_filing_within_window(self):
        records = dict(form=["8-K"]*4,items=["1.01","2.01,9.01","2.01","2.01"],
            filingDate=["2018-06-14","2018-06-15","2018-06-22","2018-06-16"],
            accessionNumber=["0000000001-18-000001","0000000001-18-000002","0000000001-18-000003","bad"],
            primaryDocument=["document.htm"]*4)
        found=closing_filings("0000012345",dt.date(2018,6,13),records)
        self.assertEqual(found,[(2,"https://www.sec.gov/Archives/edgar/data/12345/000000000118000002/document.htm")])
