import unittest

import pandas as pd

from indicators import rsi


class RsiTests(unittest.TestCase):
    def test_monotonic_rise_is_overbought_not_neutral(self):
        values = rsi(pd.Series(range(20)), period=14)
        self.assertEqual(values.iloc[-1], 100)

    def test_flat_series_is_neutral(self):
        values = rsi(pd.Series([5] * 20), period=14)
        self.assertEqual(values.iloc[-1], 50)


if __name__ == "__main__":
    unittest.main()
