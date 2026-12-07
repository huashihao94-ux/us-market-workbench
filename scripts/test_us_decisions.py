import unittest
from datetime import date, timedelta

from us_decisions import nasdaq_decisions
from us_momentum import equity_momentum, reinvested_closes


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

    def test_short_acute_rebound_exits_by_ma5(self):
        rising = [100 + i * 0.2 for i in range(230)]
        entered = self.replay(rising + [142])
        self.assertEqual(entered["shortTerm"]["position"], "acute")
        exited = self.replay(rising + [142, 146])
        self.assertEqual(exited["shortTerm"]["exitReason"], "ma5")

    def test_acute_reference_uses_five_sessions(self):
        result = self.replay([100 + i * 0.2 for i in range(230)] + [142])
        self.assertTrue(result["acuteCandidate"])
        self.assertAlmostEqual(result["acuteThreshold"], 145 * (1 - result["acuteLimit"]))


class MomentumTests(unittest.TestCase):
    def test_reinvests_distribution_on_ex_date(self):
        rows = [("2024-01-02", 100), ("2024-01-03", 98), ("2024-01-04", 99)]
        adjusted = reinvested_closes(rows, {"2024-01-03": 2})
        self.assertAlmostEqual(adjusted["2024-01-02"], adjusted["2024-01-03"])
        self.assertEqual(adjusted["2024-01-04"], 99)
        with self.assertRaises(ValueError):
            reinvested_closes([("2024-01-02", 100), ("2024-01-03", 50)], {})

    def test_official_month_end_separate_from_daily_preview(self):
        start = date(2024, 1, 1)
        sessions = [(start + timedelta(days=i)).isoformat() for i in range(153)]
        ends = {a for a, b in zip(sessions, sessions[1:]) if a[:7] != b[:7]}
        prices = dict.fromkeys(sessions, 100)
        rates = dict.fromkeys(sessions, 0)
        prices["2024-04-30"] = 99
        prices["2024-05-01"] = 102
        data = equity_momentum(prices, rates, sessions, ends, "2024-05-01")
        self.assertEqual(data["official"]["position"], "short")
        self.assertEqual(data["official"]["effective"], "2024-05-01")
        self.assertEqual(data["preview"]["position"], "cash")
        self.assertEqual(data["official"]["threshold"], 100)
        self.assertIsNone(equity_momentum(prices, {}, sessions, ends, "2024-05-01")["preview"])


if __name__ == "__main__":
    unittest.main()
