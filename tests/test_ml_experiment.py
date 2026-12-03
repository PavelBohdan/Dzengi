import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import storage
from ml_experiment import (
    FEATURE_COLUMNS,
    build_dataset,
    fit_logistic_regression,
    predict_probabilities,
    walk_forward_report,
)


class MlExperimentTests(unittest.TestCase):
    def test_dataset_uses_non_overlapping_forward_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "test.db"
            with patch.object(storage, "DB_PATH", db_path):
                storage.init_db()
                base_time = 1_700_000_000_000
                rows = [
                    [
                        base_time + index * 300_000,
                        100 + index,
                        101 + index,
                        99 + index,
                        100.5 + index,
                        10,
                        base_time + (index + 1) * 300_000 - 1,
                        1000,
                    ]
                    for index in range(40)
                ]
                storage.save_klines("BTC/USD", "5m", rows)
                for index, row in enumerate(rows):
                    storage.save_snapshot({
                        "date": f"2026-01-01T00:{index:02d}:00+00:00",
                        "symbol": "BTC/USD",
                        "interval": "5m",
                        "candle_time": row[0],
                        "price": row[4],
                        "bullish_score": 70,
                    })

                dataset = build_dataset(horizon_bars=2)

        self.assertGreater(len(dataset), 1)
        candle_times = dataset["candle_time"].to_numpy()
        self.assertTrue(np.all(np.diff(candle_times) >= 3 * 300_000))
        self.assertTrue((dataset["label"] == 1).all())

    def test_logistic_experiment_is_chronological_and_reports_baseline(self):
        count = 300
        labels = (np.arange(count) % 2).astype(int)
        data = {
            "symbol": ["BTC/USD"] * count,
            "interval": ["5m"] * count,
            "candle_time": np.arange(count, dtype=np.int64),
            "label_end_time": np.arange(count, dtype=np.int64) + 5,
            "label": labels,
        }
        data.update({column: np.zeros(count) for column in FEATURE_COLUMNS})
        data["bullish_score"] = labels * 100.0
        import pandas as pd

        report = walk_forward_report(pd.DataFrame(data), min_train_samples=100, min_test_samples=30)
        self.assertEqual(report["status"], "evaluated")
        self.assertLess(report["brier_score"], report["baseline_brier_score"])
        self.assertEqual(report["train_samples"], 235)

    def test_logistic_fit_rejects_a_single_outcome_class(self):
        with self.assertRaisesRegex(ValueError, "both outcome classes"):
            fit_logistic_regression([[0], [1]], [1, 1])

    def test_predict_probabilities_are_bounded(self):
        model = fit_logistic_regression([[0], [1]], [0, 1], iterations=100)
        probabilities = predict_probabilities(model, [[-1], [2]])
        self.assertTrue(np.all((probabilities >= 0) & (probabilities <= 1)))


if __name__ == "__main__":
    unittest.main()
