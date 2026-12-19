import unittest
from datetime import date, timedelta

from us_decisions import nasdaq_decisions
from index_snapshot import completed_session_window, complete_index, trusted_prior_index, monthly_session_window
from us_momentum import equity_momentum, reinvested_closes, merge_monthly_momentum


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


class MonthlyRetentionTests(unittest.TestCase):
    def test_outage_retains_official_not_stale_preview(self):
        signal = {"date": "2026-11-30", "effective": "2026-12-01",
                  "anchor": "2026-08-31", "excess": -.05, "price": 95,
                  "threshold": 100, "position": "short", "annualizedVolatility": .20}
        prior = {"asof": "2026-12-18", "cashAsOf": "2026-12-17",
                 "assets": {"SPY": {"official": signal, "preview": {**signal, "date": "2026-12-18"},
                                           "asof": "2026-12-18", "source": "test"}}}
        def merge(expected, formal="2026-11-30", effective="2026-12-01", previous=prior):
            return merge_monthly_momentum(previous, {"errors": {"refresh": "outage"}},
                     ["SPY", "QQQ"], expected, formal, effective, "deadline", "expiration")
        same = merge("2026-12-18")
        self.assertEqual(same["assets"]["SPY"]["official"], signal)
        self.assertEqual(same["assets"]["SPY"]["preview"]["date"], "2026-12-18")
        self.assertNotIn("QQQ", same["assets"])
        later = merge("2026-12-21", previous=same)
        self.assertEqual(later["assets"]["SPY"]["official"], signal)
        self.assertIsNone(later["assets"]["SPY"]["preview"])
        self.assertFalse(merge("2026-12-31", "2026-12-31", "2027-01-04")["assets"])

    def test_monthly_expiration(self):
        self.assertEqual(monthly_session_window("2026-12-18")[:2],
                         ("2026-11-30", "2026-12-01"))
        self.assertEqual(monthly_session_window("2026-12-31")[:2],
                         ("2026-12-31", "2027-01-04"))


class IndexSnapshotTests(unittest.TestCase):
    def snapshot(self):
        from datetime import datetime, timezone
        expected, _ = completed_session_window(datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc))
        end = date.fromisoformat(expected)
        rows = [{"d": (end-timedelta(days=219-i)).isoformat(), "v": 100.0} for i in range(220)]
        return {"asof": expected, "source": "verified test fixture", "recent": rows,
                "price": 100.0, "ma200": 100.0, "decisions": {"asof": expected}}

    def test_same_session_refresh_failure_preserves_prior(self):
        x = self.snapshot()
        prior = {"status": "ok", "errors": [], "updatedAt": "2026-12-18T21:42:00Z",
                 "indices": {"nasdaq": x}}
        retained = trusted_prior_index(prior, "nasdaq", x["asof"])
        self.assertEqual(retained["refreshState"], "retained_same_session")
        self.assertEqual(retained["validatedAt"], prior["updatedAt"])
        self.assertFalse(retained["stale"])
        self.assertIsNotNone(trusted_prior_index({"status": "partial", "indices": {"nasdaq": retained}},
                                                 "nasdaq", x["asof"]))
        self.assertIsNone(trusted_prior_index(prior, "nasdaq", "2026-12-21"))

    def test_reject_unverified_or_inconsistent_snapshot(self):
        x = self.snapshot()
        old = {"status": "partial", "errors": ["failed"], "updatedAt": "2026-12-18T23:59:00Z",
               "indices": {"nasdaq": x}}
        self.assertIsNone(trusted_prior_index(old, "nasdaq", x["asof"]))
        self.assertFalse(complete_index({**x, "ma200": 97}, "nasdaq", x["asof"]))
        self.assertFalse(complete_index({**x, "decisions": {"asof": "2026-12-17"}}, "nasdaq", x["asof"]))
        self.assertIsNone(trusted_prior_index({"status": "ok", "updatedAt": "t",
               "indices": {"nasdaq": {**x, "source": "source（旧缓存）"}}}, "nasdaq", x["asof"]))

    def test_weekend_and_next_session_boundary(self):
        from datetime import datetime, timezone
        def at(day, hour, minute=0):
            return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)
        session, deadline = completed_session_window(at(19, 8))
        self.assertEqual(session, "2026-12-18")
        self.assertEqual(datetime.fromisoformat(deadline), at(21, 21, 20))
        self.assertEqual(completed_session_window(at(21, 21, 19))[0], "2026-12-18")
        self.assertEqual(completed_session_window(at(21, 21, 20))[0], "2026-12-21")

if __name__ == "__main__":
    unittest.main()
