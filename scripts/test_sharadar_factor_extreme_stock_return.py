import unittest
from sharadar_extreme_stock_return import reconcile_stock_month_return as reconcile


class ExtremeStockMonthTest(unittest.TestCase):
    def test_trigger_is_strictly_greater_than_200_percent(self):
        self.assertEqual(reconcile(2.0), (2.0, "original"))

    def test_uncorroborated_does_not_invent_mismatch_threshold(self):
        self.assertEqual(reconcile(4.0, start_cap=100, end_cap=110),
                         (None, "review_mismatch_not_established"))

    def test_evidence_based_replace_and_keep(self):
        for status, expected in [
            ("contradicted_same_security", (.25, "substituted_verified_cap_return")),
            ("agrees", (4.0, "original_corroborated")),
        ]:
            self.assertEqual(reconcile(4.0, evidence=status, start_cap=100, end_cap=125), expected)

    def test_never_repair_missing_quote_or_cap_with_assumption(self):
        self.assertEqual(reconcile(None, evidence="contradicted_same_security",
                                   start_cap=100, end_cap=125), (None, "invalid_or_missing_price_return"))
        self.assertEqual(reconcile(4.0, evidence="contradicted_same_security", start_cap=100),
                         (None, "review_missing_valid_cap_pair"))
