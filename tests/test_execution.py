import unittest
import time

from execution import short_returns, simulate_short_exit
from indicators import INTERVAL_MINUTES
from positions import _evaluate_one


class ExecutionTests(unittest.TestCase):
    def test_gap_through_stop_exits_at_open(self):
        outcome, exit_price, bars, _ = simulate_short_exit(
            [{"open": 106, "high": 108, "low": 99, "close": 102}],
            target=95,
            stop=105,
        )
        self.assertEqual((outcome, exit_price, bars), ("no", 106, 1))

    def test_same_candle_target_and_stop_is_ambiguous(self):
        outcome, exit_price, _, _ = simulate_short_exit(
            [{"open": 100, "high": 106, "low": 94, "close": 101}],
            target=95,
            stop=105,
        )
        self.assertEqual(outcome, "ambiguous")
        self.assertIsNone(exit_price)

    def test_net_return_is_unknown_without_both_cost_inputs(self):
        gross, net = short_returns(100, 98, 0.1, None)
        self.assertEqual(gross, 2)
        self.assertIsNone(net)

    def test_costs_reduce_short_return(self):
        gross, net = short_returns(100, 98, 0.1, 0.05)
        self.assertEqual(gross, 2)
        self.assertLess(net, gross)

    def test_evaluator_enters_at_next_open_and_counts_only_bars_until_exit(self):
        step = INTERVAL_MINUTES["5m"] * 60_000
        now = int(time.time() * 1000)
        first_open = now - step * 5
        prices = [
            (100, 102, 98, 101),
            (100, 102, 95, 96),
            (96, 99, 94, 97),
            (97, 99, 96, 98),
        ]
        rows = [
            [
                first_open + index * step, open_price, high, low, close, 10,
                first_open + (index + 1) * step - 1, 1000, 1, 5, 500, 0,
            ]
            for index, (open_price, high, low, close) in enumerate(prices)
        ]

        class FakeClient:
            def klines(self, **kwargs):
                return rows

        result = _evaluate_one(FakeClient(), {
            "position_id": "signal",
            "symbol": "BTC/USD",
            "interval": "5m",
            "candle_time": first_open - step,
            "evaluation_horizon_bars": 4,
            "entry_price": 100,
            "target_1": 95,
            "target_2": 90,
            "invalidation_level": 105,
            "commission_pct_per_side": None,
            "slippage_pct": None,
        })
        self.assertEqual(result["analysis_correct"], "yes")
        self.assertEqual(result["entry_price"], 100)
        self.assertEqual(result["exit_price"], 95)
        self.assertEqual(result["bars_checked"], 2)
        self.assertAlmostEqual(result["gross_return_pct"], 5)


if __name__ == "__main__":
    unittest.main()
