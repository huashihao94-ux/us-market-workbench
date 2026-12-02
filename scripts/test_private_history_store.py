"""Offline regression tests for encrypted, resumable Tushare SQLite history."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from private_history_store import encrypt, decrypt, check_database


class HistoryArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.db = base / "source.sqlite"
        self.enc = base / "history.enc"
        self.dst = base / "restored.sqlite"
        self.old_key = os.environ.get("WORKBENCH_DATA_KEY")
        os.environ["WORKBENCH_DATA_KEY"] = "offline-test-only-" + "T" * 48
        self.addCleanup(self.restore_key)
        with sqlite3.connect(self.db) as con:
            con.execute("CREATE TABLE daily (d text primary key, rows text not null)")
            for d in ("20170103", "20170104", "20261201"):
                con.execute("INSERT INTO daily VALUES (?, ?)", (d, '[{"ts_code":"600036.SH","pe_ttm":6.1}]'))

    def restore_key(self):
        if self.old_key is None:
            os.environ.pop("WORKBENCH_DATA_KEY", None)
        else:
            os.environ["WORKBENCH_DATA_KEY"] = self.old_key

    def test_roundtrip_and_integrity(self):
        encrypt(self.db, self.enc)
        self.assertTrue(self.enc.exists())
        self.assertNotIn(b"600036.SH", self.enc.read_bytes())
        decrypt(self.enc, self.dst)
        self.assertEqual(check_database(self.dst), (3, "20170103", "20261201"))

    def test_wrong_password_and_tamper_rejected(self):
        encrypt(self.db, self.enc)
        os.environ["WORKBENCH_DATA_KEY"] = "different-test-only-" + "K" * 48
        with self.assertRaises(Exception):
            decrypt(self.enc, self.dst)
        self.assertFalse(self.dst.exists())
        os.environ["WORKBENCH_DATA_KEY"] = "offline-test-only-" + "T" * 48
        raw = bytearray(self.enc.read_bytes())
        raw[len(raw)//2] ^= 0x01
        self.enc.write_bytes(raw)
        with self.assertRaises(Exception):
            decrypt(self.enc, self.dst)
        self.assertFalse(self.dst.exists())


if __name__ == "__main__":
    unittest.main()
