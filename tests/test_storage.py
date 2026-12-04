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

    def test_load_klines_returns_latest_rows_in_chronological_order(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            with patch.object(storage, "DB_PATH", db_path):
                storage.init_db()
                storage.save_klines(
                    "ARQQ",
                    "5m",
                    [[i, 1, 2, 0.5, 1.5, 10] for i in range(1, 5)],
                )

                rows = storage.load_klines("ARQQ", "5m", limit=2)

        self.assertEqual([row[0] for row in rows], [3, 4])
        self.assertEqual(len(rows[0]), 6)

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

    def test_reports_can_exclude_inactive_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            with patch.object(storage, "DB_PATH", db_path):
                storage.init_db()
                records = (
                    ("BTC%2FUSD_LEVERAGE", "btc1", "yes"),
                    ("BTC%2FUSD_LEVERAGE", "btc2", "yes"),
                    ("INACTIVE%2FUSD_LEVERAGE", "inactive", "no"),
                )
                for index, (symbol, position_id, result) in enumerate(records, 1):
                    storage.save_signal({
                        "position_id": position_id,
                        "created_at": f"2026-01-01T00:0{index}:00+00:00",
                        "symbol": symbol,
                        "interval": "5m",
                        "bearish_score": 75,
                        "status": "open",
                    })
                    storage.complete_signal({
                        "position_id": position_id,
                        "checked_at": "2026-01-01T00:10:00+00:00",
                        "symbol": symbol,
                        "interval": "5m",
                        "analysis_correct": result,
                    })

                active = ["BTC/USD_LEVERAGE"]
                self.assertEqual(storage.performance_report(active)["yes"], 2)
                self.assertEqual(storage.performance_report(active)["no"], 0)
                self.assertEqual(len(storage.score_calibration(active)), 1)
                self.assertEqual(storage.holdout_report(active)["target_hits"], 1)

    def test_open_signals_are_separated_by_direction_and_strategy(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            with patch.object(storage, "DB_PATH", db_path):
                storage.init_db()
                storage.save_signal({
                    "position_id": "btc-breakout",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "symbol": "BTC/USD",
                    "interval": "5m",
                    "candle_time": 1,
                    "direction": "long",
                    "strategy": "breakout",
                    "score": 82,
                    "status": "open",
                })
                self.assertTrue(storage.has_open_signal("BTC/USD"))
                self.assertTrue(storage.has_open_signal("BTC/USD", "long", "breakout"))
                self.assertFalse(storage.has_open_signal("BTC/USD", "long", "pullback"))
                self.assertFalse(storage.has_open_signal("BTC/USD", "short", "bearish_score"))
                self.assertTrue(storage.has_signal(
                    "BTC/USD", "5m", 1, "long", "breakout"
                ))
                self.assertFalse(storage.has_signal(
                    "BTC/USD", "5m", 1, "long", "pullback"
                ))

                storage.complete_signal({
                    "position_id": "btc-breakout",
                    "checked_at": "2026-01-01T00:10:00+00:00",
                    "symbol": "BTC/USD",
                    "interval": "5m",
                    "direction": "long",
                    "strategy": "breakout",
                    "analysis_correct": "yes",
                    "gross_return_pct": 1.0,
                })
                performance = storage.performance_by_group()
                self.assertEqual(performance.iloc[0]["direction"], "long")
                self.assertEqual(performance.iloc[0]["strategy"], "breakout")


if __name__ == "__main__":
    unittest.main()
