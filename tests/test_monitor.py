import os
import unittest
from unittest.mock import Mock, patch

import monitor
from dzengi_client import DEFAULT_BASE_URL, DEMO_BASE_URL


class MonitorStartupTests(unittest.TestCase):
    def test_monitor_uses_live_market_data_and_ignores_trading_overrides(self):
        config = {
            "symbols": ["ARQQ", "XRP%2FUSD", "DOGE%2FUSD"],
            "interval": "5m",
            "limit": 300,
            "alert_threshold": 70,
            "bullish_alert_threshold": 65,
            "breakout_alert_threshold": 70,
            "pullback_alert_threshold": 70,
            "auto_trading_enabled": True,
            "trading_mode": "demo",
            "commission_pct_per_side": None,
            "slippage_pct": None,
            "evaluation_horizon_bars": 16,
            "check_interval_seconds": 300,
        }
        client = Mock()
        client.sync_server_time.return_value = "server-time"

        with (
            patch.dict(
                os.environ,
                {
                    "RUN_ONCE": "true",
                    "DZENGI_BASE_URL": DEMO_BASE_URL,
                    "DZENGI_SYMBOLS": "ARQQ",
                    "AUTO_TRADING_ENABLED": "true",
                    "DZENGI_TRADING_MODE": "demo",
                },
                clear=True,
            ),
            patch.object(monitor, "load_dotenv"),
            patch.object(monitor, "load_config", return_value=config),
            patch.object(monitor, "init_db"),
            patch.object(monitor, "DzengiClient", return_value=client) as client_factory,
            patch.object(monitor, "run_cycle") as run_cycle,
        ):
            monitor.main()

        client_factory.assert_called_once_with(base_url=DEFAULT_BASE_URL)
        self.assertEqual(
            run_cycle.call_args.args[1],
            ["ARQQ", "XRP%2FUSD", "DOGE%2FUSD"],
        )
        settings = run_cycle.call_args.args[2]
        self.assertFalse(settings["auto_trading_enabled"])
        self.assertEqual(settings["trading_mode"], "live")


if __name__ == "__main__":
    unittest.main()
