import unittest
from smallcap_v2_dated_selection import build_candidate

class TestCandidate(unittest.TestCase):
    def setUp(self):
        self.pair = dict(signal="2026-11-30", effective="2026-12-01")
        self.a = dict(mode="author_v2_monthly_targets_only",signal="20261130",execution="20261201",
                      stocks=[dict(rank=i,code=str(i),name=str(i)) for i in range(1,21)])
        self.q = dict(self.a,mode="author_v2_monthly_target_preview",previousTargetsSameOrder=True,icMonths=12,usedAuthorFallback=False)

    def test_canonical_dates_and_provenance(self):
        r=build_candidate(self.pair,self.q,self.a,11,22)
        self.assertEqual((r["signal"],r["execution"],r["sourceRun"],r["sourceArtifact"]),("2026-11-30","2026-12-01",11,22))
        self.assertNotIn("verifiedSizing",r)

    def test_reject_mismatch_fallback_order_and_missing_provenance(self):
        for q,n in [(dict(self.q,signal="20261129"),11),(dict(self.q,usedAuthorFallback=True),11),
                    (dict(self.q,stocks=self.q["stocks"][::-1]),11),(self.q,0)]:
            with self.subTest(q=q,n=n), self.assertRaises(ValueError):
                build_candidate(self.pair,q,self.a,n,22)

if __name__ == "__main__":
    unittest.main()
