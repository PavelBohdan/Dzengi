import unittest

import numpy as np
import pandas as pd

from indicators import bullish_candidates


class BullishStrategyTests(unittest.TestCase):
    @staticmethod
    def higher_timeframe():
        close = np.linspace(80, 100, 80)
        return pd.DataFrame({
            "open": close - 0.1,
            "high": close + 0.2,
            "low": close - 0.2,
            "close": close,
            "volume": np.full(len(close), 10.0),
        })

    @staticmethod
    def base_frame(last_open, last_high, last_low, last_close):
        frame = pd.DataFrame({
            "open": np.full(30, 100.0),
            "high": np.full(30, 100.2),
            "low": np.full(30, 99.8),
            "close": np.full(30, 100.0),
            "volume": np.full(30, 10.0),
        })
        frame.loc[29, ["open", "high", "low", "close"]] = [
            last_open, last_high, last_low, last_close
        ]
        return frame

    @staticmethod
    def result(**updates):
        result = {
            "price": 101.5,
            "atr": 1.0,
            "support": 95.0,
            "resistance": 100.2,
            "ema20": 100.0,
            "rsi": 60.0,
            "volume_ratio": 2.0,
            "bullish_score": 80.0,
            "bullish_confirmed": 1,
            "bullish_reasons": ["Тест бычьего импульса"],
            "candle_time": 123,
        }
        result.update(updates)
        return result

    def test_bullish_score_generates_a_long_candidate(self):
        frame = self.base_frame(100, 102, 99.5, 101.5)
        candidates = bullish_candidates(
            frame,
            self.higher_timeframe(),
            self.result(),
            {"bullish_alert_threshold": 65},
        )
        self.assertIn("bullish_score", {item["strategy"] for item in candidates})

    def test_strategy_signals_require_bullish_score_and_confirmation(self):
        frame = self.base_frame(100.5, 101.6, 100.4, 101.5)
        settings = {
            "bullish_alert_threshold": 65,
            "breakout_alert_threshold": 70,
            "pullback_alert_threshold": 70,
            "breakout_volume_ratio": 1.5,
        }

        for updates in (
            {"bullish_score": 64.9},
            {"bullish_confirmed": 0},
        ):
            with self.subTest(updates=updates):
                candidates = bullish_candidates(
                    frame,
                    self.higher_timeframe(),
                    self.result(**updates),
                    settings,
                )
                self.assertEqual(candidates, [])

    def test_breakout_requires_closed_close_volume_and_higher_trend(self):
        frame = self.base_frame(100.5, 101.6, 100.4, 101.5)
        result = self.result()
        candidates = bullish_candidates(
            frame,
            self.higher_timeframe(),
            result,
            {"breakout_alert_threshold": 70, "breakout_volume_ratio": 1.5},
        )
        self.assertIn("breakout", {item["strategy"] for item in candidates})
        breakout = next(item for item in candidates if item["strategy"] == "breakout")
        self.assertEqual(breakout["bullish_score"], result["bullish_score"])

        candidates_without_higher_trend = bullish_candidates(
            frame,
            self.higher_timeframe().assign(close=lambda rows: 100 - rows["close"]),
            result,
            {"breakout_alert_threshold": 70, "breakout_volume_ratio": 1.5},
        )
        self.assertNotIn(
            "breakout", {item["strategy"] for item in candidates_without_higher_trend}
        )

    def test_pullback_requires_ema_reclaim_and_higher_trend(self):
        frame = self.base_frame(100.2, 101.0, 99.8, 100.8)
        frame.loc[28, "close"] = 100.4
        candidates = bullish_candidates(
            frame,
            self.higher_timeframe(),
            self.result(price=100.8, volume_ratio=1.0),
            {"pullback_ema_tolerance_pct": 1.0, "pullback_alert_threshold": 70},
        )
        self.assertIn("pullback", {item["strategy"] for item in candidates})


if __name__ == "__main__":
    unittest.main()
