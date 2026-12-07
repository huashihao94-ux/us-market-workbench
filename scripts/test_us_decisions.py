import unittest
from datetime import date, timedelta

from us_decisions import nasdaq_decisions


class DecisionTests(unittest.TestCase):
    def replay(self, closes):
        start = date(2020, 1, 1)
        rows = [((start + timedelta(days=i)).isoformat(), close)
                for i, close in enumerate(closes)]
        averages = [sum(closes[max(0, i - 199):i + 1]) / 200
                    for i in range(len(closes))]
        return nasdaq_decisions(rows, averages)

    def test_warmup(self):
        self.assertIsNone(self.replay([100] * 219))

    def test_entry_expiry_and_cooldown(self):
        history = [80] * 170 + [120] * 60
        entry = self.replay(history + [70])
        self.assertEqual(entry["deepEvent"], "entry")
        self.assertEqual(entry["deepSessionsRemaining"], 20)
        before = self.replay(history + [70] * 20)
        self.assertEqual(before["target"], "long")
        self.assertEqual(before["deepSessionsRemaining"], 1)
        expiry = self.replay(history + [70] * 21)
        self.assertEqual(expiry["deepEvent"], "expiry")
        self.assertEqual(expiry["target"], "cash")
        self.assertLess(expiry["cooldown"], -0.10)
        self.assertEqual(self.replay(history + [70] * 22)["target"], "cash")
        self.assertIsNone(self.replay(history + [70] * 21 + [130])["cooldown"])

    def test_acute_reference_uses_five_sessions(self):
        result = self.replay([100 + i * 0.2 for i in range(230)] + [142])
        self.assertTrue(result["acuteCandidate"])
        self.assertAlmostEqual(result["acuteThreshold"], 145 * (1 - result["acuteLimit"]))


if __name__ == "__main__":
    unittest.main()
