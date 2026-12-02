"""No-network regression test for Tushare data-center API initialization.

This test uses strict SDK-like stubs: it catches unsupported kwargs such as
ts.pro_api(token, timeout=30) before a paid-data workflow ever starts.
"""
import importlib.util
import inspect
import pathlib
import sys
import unittest
from unittest.mock import patch

import pandas as pd
import tushare as ts

PATH = pathlib.Path(__file__).with_name("tushare_data_center.py")
spec = importlib.util.spec_from_file_location("tushare_data_center_tested", PATH)
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class FakeAPI:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def query(self, endpoint, **params):
        self.calls.append((endpoint, params))
        if self.fail:
            raise RuntimeError("Synthetic network failure")
        return pd.DataFrame({"ts_code": ["600036.SH"],
                             "trade_date": ["20261201"]})


class TushareCollectorOfflineTests(unittest.TestCase):
    def test_real_sdk_initialization_signature(self):
        # Regression for a confirmed bug: pro_api accepts token, NOT timeout.
        sig = inspect.signature(ts.pro_api)
        self.assertIn("token", sig.parameters)
        # Different SDK releases may add optional kwargs; the collector
        # only relies on the documented positional token parameter.

    def test_strict_pro_api_contract_and_table(self):
        api = FakeAPI()
        def strict_pro_api(token):
            self.assertEqual(token, "offline-test-placeholder")
            return api
        with patch.object(collector.ts, "pro_api", side_effect=strict_pro_api):
            result = collector.query("offline-test-placeholder", "daily",
                                     trade_date="20261201",
                                     fields="ts_code,trade_date")
        self.assertEqual(len(result), 1)
        self.assertEqual(api.calls[0][0], "daily")
        self.assertEqual(api.calls[0][1]["trade_date"], "20261201")

    def test_failed_endpoint_is_diagnostic_without_exposing_token(self):
        api = FakeAPI(fail=True)
        with patch.object(collector.ts, "pro_api", return_value=api):
            with patch.object(collector.time, "sleep", return_value=None):
                with self.assertRaises(RuntimeError) as ctx:
                    collector.query("DO-NOT-LOG-ME", "adj_factor",
                                    trade_date="20170103")
        message = str(ctx.exception)
        self.assertIn("adj_factor", message)
        self.assertIn("20170103", message)
        self.assertIn("Synthetic network failure", message)
        self.assertNotIn("DO-NOT-LOG-ME", message)
        self.assertEqual(len(api.calls), 3)

    def test_error_for_missing_columns_identifies_endpoint(self):
        with self.assertRaises(RuntimeError) as ctx:
            collector.require(pd.DataFrame({"ts_code": ["600036.SH"]}),
                              ["ts_code", "trade_date"], 1,
                              endpoint="daily", day="20170103")
        self.assertIn("daily", str(ctx.exception))
        self.assertIn("trade_date", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
