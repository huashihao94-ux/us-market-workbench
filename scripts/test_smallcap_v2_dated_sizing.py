import unittest
from smallcap_v2_dated_sizing import build
class Proof(unittest.TestCase):
    def test_proof(self):
        pair=dict(signal="2026-11-30",effective="2026-12-01")
        run=dict(id=1,head_sha="abc",path="x",conclusion="success")
        job=dict(id=2,run_id=1,conclusion="success")
        p=dict(signal="20261130",lastReturnClose="20261130",firstReturnClose="20260831",sessions=60,postSection32FullChainRecomputed=True,bothCheckpointNAVsMatch=True,productionChanged=False,annualizedVolatility=.32,target=.5)
        pin=(1,"abc","x",2)
        self.assertEqual(build(pair,run,job,p,pin)["targetPercent"],50)
        for delta in [dict(sessions=59),dict(signal="20261030"),dict(target=.7),dict(annualizedVolatility=float("nan")),dict(bothCheckpointNAVsMatch=False)]:
            with self.subTest(delta=delta), self.assertRaises(ValueError): build(pair,run,job,p|delta,pin)
        with self.assertRaises(ValueError): build(pair,run|dict(head_sha="bad"),job,p,pin)
