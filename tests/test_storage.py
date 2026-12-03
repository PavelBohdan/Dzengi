import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage


class StorageTests(unittest.TestCase):
    def test_wilson_interval_is_bounded_for_small_samples(self):
        low, high = storage.wilson_interval(2, 2)
        self.assertLess(low, 100)
        self.assertEqual(high, 100)

    def test_completing_signal_twice_persists_one_result(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            with patch.object(storage, "DB_PATH", db_path):
                storage.init_db()
                storage.save_signal({
                    "position_id": "test-signal",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "symbol": "BTC/USD",
                    "interval": "5m",
                    "status": "open",
                })
                result = {
                    "position_id": "test-signal",
                    "checked_at": "2026-01-01T00:05:00+00:00",
                    "symbol": "BTC/USD",
                    "interval": "5m",
                    "analysis_correct": "yes",
                    "gross_return_pct": 1.0,
                }
                storage.complete_signal(result)
                storage.complete_signal(result)

                with sqlite3.connect(db_path) as connection:
                    count = connection.execute(
                        "SELECT COUNT(*) FROM signal_results WHERE position_id = ?",
                        ("test-signal",),
                    ).fetchone()[0]
                    status = connection.execute(
                        "SELECT status FROM signals WHERE position_id = ?",
                        ("test-signal",),
                    ).fetchone()[0]
                self.assertEqual(count, 1)
                self.assertEqual(status, "closed")


if __name__ == "__main__":
    unittest.main()
