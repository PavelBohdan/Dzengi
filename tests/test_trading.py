import hashlib
import hmac
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import storage
from dzengi_client import DEFAULT_BASE_URL, DEMO_BASE_URL, DzengiClient
import report
from trading import (
    LIVE_CONFIRMATION,
    _validate_mode,
    execute_signal,
    size_short_order,
    sync_execution_trades,
)


class TradingTests(unittest.TestCase):
    def test_auto_execution_is_disabled_by_default_without_client_access(self):
        client = Mock()
        result = execute_signal(client, {}, {}, {"auto_trading_enabled": False})

        self.assertEqual(result["status"], "disabled")
        client.assert_not_called()

    def test_short_size_rounds_down_and_keeps_risk_inside_budget(self):
        order = size_short_order(
            entry_price="100",
            stop_loss="102",
            take_profit="96",
            risk_budget_usd="1",
            min_volume="0.1",
            max_volume="10",
            min_step="0.1",
            tick_size="0.01",
            spread="0.2",
            fee_pct="0.1",
        )

        self.assertEqual(order["quantity"], Decimal("0.4"))
        self.assertLessEqual(order["estimated_risk_usd"], 1)
        self.assertEqual(order["stop_loss"], 102)

    def test_short_size_refuses_minimum_volume_that_exceeds_budget(self):
        with self.assertRaisesRegex(ValueError, "Minimum volume"):
            size_short_order(
                entry_price=100,
                stop_loss=102,
                take_profit=96,
                risk_budget_usd=1,
                min_volume=1,
                max_volume=10,
                min_step=1,
                tick_size=0.01,
                spread=0.2,
                fee_pct=0.1,
            )

    def test_live_mode_requires_two_separate_confirmations(self):
        settings = {
            "leverage_order_semantics_confirmed": True,
            "trading_mode": "live",
            "allow_live_trading": False,
            "live_trading_confirmation": LIVE_CONFIRMATION,
        }

        with self.assertRaisesRegex(RuntimeError, "two explicit confirmation"):
            _validate_mode(Mock(base_url=DEFAULT_BASE_URL), settings)

        settings["allow_live_trading"] = True
        _validate_mode(Mock(base_url=DEFAULT_BASE_URL), settings)

    def test_demo_mode_requires_demo_endpoint_and_protection_confirmation(self):
        settings = {
            "leverage_order_semantics_confirmed": False,
            "trading_mode": "demo",
        }
        with self.assertRaisesRegex(RuntimeError, "verified in demo"):
            _validate_mode(Mock(base_url=DEMO_BASE_URL), settings)

        settings["leverage_order_semantics_confirmed"] = True
        with self.assertRaisesRegex(RuntimeError, "official demo"):
            _validate_mode(Mock(base_url=DEFAULT_BASE_URL), settings)
        _validate_mode(Mock(base_url=DEMO_BASE_URL), settings)

    def test_signed_query_uses_same_encoded_string_for_signature_and_request(self):
        client = DzengiClient(api_key="test-key", api_secret="test-secret")
        response = Mock(status_code=200, text="")
        response.json.return_value = {"status": "OK"}
        client.session.request = Mock(return_value=response)

        with patch.object(client, "now_ms", return_value=123):
            client._request(
                "GET",
                "/api/v1/test",
                {"symbol": "BTC%2FUSD_LEVERAGE", "note": "a b"},
                signed=True,
            )

        url = client.session.request.call_args.args[1]
        query = parse_qs(urlsplit(url).query)
        signed_query = "symbol=BTC%2FUSD_LEVERAGE&note=a%20b&timestamp=123&recvWindow=5000"
        expected_signature = hmac.new(
            b"test-secret", signed_query.encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual(query["signature"], [expected_signature])
        self.assertEqual(query["symbol"], ["BTC/USD_LEVERAGE"])
        self.assertEqual(client.session.request.call_args.kwargs["headers"]["X-MBX-APIKEY"], "test-key")


class ExecutionStorageTests(unittest.TestCase):
    @staticmethod
    def save_tracked_order(signal_id, status, position_id=None):
        order = {
            "signal_id": signal_id,
            "risk_day": "2026-12-03",
            "created_at": "2026-12-03T12:00:00+00:00",
            "updated_at": "2026-12-03T12:00:00+00:00",
            "symbol": "BTC%2FUSD_LEVERAGE",
            "environment": "demo",
            "order_type": "MARKET",
            "side": "SELL",
            "quantity": 0.1,
            "estimated_risk_usd": 1.0,
            "entry_price": 100.0,
            "stop_loss": 101.0,
            "take_profit": 98.0,
            "leverage": 2,
            "status": status,
        }
        storage.reserve_execution_order(order, 5)
        storage.update_execution_order(
            signal_id,
            order_id=f"order-{signal_id}",
            position_id=position_id,
            status=status,
        )

    @staticmethod
    def make_client(create_order):
        client = Mock(base_url=DEMO_BASE_URL)
        client.trading_positions.return_value = []
        client.open_orders.return_value = []
        client.order_book.return_value = {
            "status": "OK",
            "payload": {"bids": [["100", "1"]], "asks": [["100.2", "1"]]},
        }
        client.trading_limits.return_value = {
            "status": "OK",
            "payload": [{
                "symbol": "BTC/USD_LEVERAGE",
                "minVolume": 0.1,
                "maxVolume": 10,
                "minStep": 0.1,
                "tickSize": 0.01,
            }],
        }
        client.trading_fees.return_value = {
            "status": "OK",
            "payload": [{"symbol": "BTC/USD_LEVERAGE", "fee": 0.1}],
        }
        client.leverage_settings.return_value = {
            "status": "OK",
            "payload": {"values": [2, 5]},
        }
        client.account.return_value = {
            "status": "OK",
            "payload": {
                "canTrade": True,
                "balances": [{
                    "accountId": "demo-usd",
                    "asset": "USD",
                    "collateralCurrency": True,
                    "free": 100,
                    "default": True,
                }],
            },
        }
        if isinstance(create_order, BaseException):
            client.create_order.side_effect = create_order
        else:
            client.create_order.return_value = create_order
        return client

    @staticmethod
    def execution_inputs():
        position = {
            "position_id": "signal-demo",
            "symbol": "BTC%2FUSD_LEVERAGE",
            "entry_price": 100,
            "target_1": 96,
            "invalidation_level": 102,
        }
        signal = {
            "confirmed": True,
            "bearish_score": 80,
            "price": 100,
        }
        settings = {
            "auto_trading_enabled": True,
            "trading_mode": "demo",
            "leverage_order_semantics_confirmed": True,
            "entry_order_type": "MARKET",
            "alert_threshold": 70,
            "max_risk_per_trade_usd": 1,
            "max_daily_risk_usd": 5,
            "max_order_deviation_pct": 0.5,
            "max_spread_pct": 0.3,
        }
        return position, signal, settings

    def test_confirmed_demo_signal_is_sized_reserved_and_submitted_once(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(storage, "DB_PATH", Path(directory) / "execution.db"):
                storage.init_db()
                client = self.make_client({
                    "status": "OK",
                    "payload": {"orderId": "demo-order-1", "status": "NEW"},
                })
                position, signal, settings = self.execution_inputs()

                result = execute_signal(client, position, signal, settings)

                self.assertEqual(result["status"], "accepted")
                self.assertEqual(result["order_id"], "demo-order-1")
                self.assertEqual(client.create_order.call_count, 1)
                self.assertEqual(client.create_order.call_args.kwargs["quantity"], "0.4")
                self.assertEqual(client.create_order.call_args.kwargs["leverage"], 2)
                self.assertEqual(storage.get_execution_order("signal-demo")["status"], "accepted")
                self.assertLessEqual(result["estimated_risk_usd"], 1)

    def test_uncertain_order_submission_is_recorded_and_never_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(storage, "DB_PATH", Path(directory) / "execution.db"):
                storage.init_db()
                client = self.make_client(TimeoutError("request timed out"))
                position, signal, settings = self.execution_inputs()

                with self.assertRaisesRegex(TimeoutError, "timed out"):
                    execute_signal(client, position, signal, settings)
                result = execute_signal(client, position, signal, settings)

                self.assertEqual(result["status"], "blocked")
                self.assertEqual(client.create_order.call_count, 1)
                self.assertEqual(storage.get_execution_order("signal-demo")["status"], "unknown")

    def test_sync_marks_bot_position_active_and_stores_actual_fill(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(storage, "DB_PATH", Path(directory) / "execution.db"):
                storage.init_db()
                self.save_tracked_order("signal-active", "accepted")
                client = Mock(base_url=DEMO_BASE_URL)
                client.trading_positions.return_value = [{
                    "id": "position-active",
                    "orderId": "order-signal-active",
                    "symbol": "BTC/USD_LEVERAGE",
                    "openQuantity": 0.08,
                    "openPrice": 100.25,
                    "state": "ACTIVE",
                }]
                client.trading_positions_history.return_value = {
                    "status": "OK",
                    "payload": {"history": []},
                }

                self.assertEqual(sync_execution_trades(client), 1)
                result = storage.get_execution_order("signal-active")
                self.assertEqual(result["status"], "active")
                self.assertEqual(result["position_id"], "position-active")
                self.assertEqual(result["executed_quantity"], 0.08)
                self.assertEqual(result["actual_entry_price"], 100.25)

    def test_sync_records_history_only_for_known_bot_position(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(storage, "DB_PATH", Path(directory) / "execution.db"):
                storage.init_db()
                self.save_tracked_order("signal-closed", "active", "position-closed")
                client = Mock(base_url=DEMO_BASE_URL)
                client.trading_positions.return_value = []
                client.trading_positions_history.return_value = {
                    "status": "OK",
                    "payload": {"history": [
                        {
                            "positionId": "position-closed",
                            "quantity": -0.08,
                            "price": 102.0,
                            "rplConverted": -1.5,
                            "fee": -0.2,
                            "execTimestamp": 1796300000000,
                            "status": "CLOSED",
                        },
                        {
                            "positionId": "manual-position",
                            "quantity": -2,
                            "price": 50,
                            "rplConverted": 12,
                            "execTimestamp": 1796300000000,
                            "status": "CLOSED",
                        },
                    ]},
                }

                self.assertEqual(sync_execution_trades(client), 1)
                result = storage.get_execution_order("signal-closed")
                self.assertEqual(result["status"], "closed")
                self.assertEqual(result["executed_quantity"], 0.08)
                self.assertEqual(result["close_price"], 102)
                self.assertEqual(result["realized_pnl_usd"], -1.5)
                self.assertEqual(result["fees_usd"], -0.2)
                self.assertIsNotNone(result["closed_at"])
                self.assertIsNone(storage.get_execution_order("manual-position"))

    def test_report_renders_bot_trade_sections_without_market_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "report.db"
            output = root / "index.html"
            with patch.object(storage, "DB_PATH", db_path), \
                    patch.object(report, "OUTPUT_DIR", root), \
                    patch.object(report, "OUTPUT_FILE", output), \
                    patch.object(report, "active_symbols", return_value={"BTC/USD_LEVERAGE"}):
                storage.init_db()
                self.save_tracked_order("signal-active", "active", "position-active")
                storage.update_execution_order(
                    "signal-active",
                    executed_quantity=0.1,
                    actual_entry_price=100,
                )
                self.save_tracked_order("signal-closed", "closed", "position-closed")
                storage.update_execution_order(
                    "signal-closed",
                    executed_quantity=0.1,
                    actual_entry_price=100,
                    close_price=99,
                    realized_pnl_usd=1,
                    fees_usd=-0.1,
                    closed_at="2026-12-03T13:00:00+00:00",
                    exchange_status="CLOSED",
                )

                report.build_report()
                page = output.read_text(encoding="utf-8")

                self.assertLess(page.index("Открытые сигналы"), page.index("Активные сделки бота"))
                self.assertIn("Активные сделки бота", page)
                self.assertIn("Прошедшие сделки бота", page)
                self.assertIn("1.00 USD", page)

    def test_report_separates_directional_strategy_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "report.db"
            output = root / "index.html"
            with patch.object(storage, "DB_PATH", db_path), \
                    patch.object(report, "OUTPUT_DIR", root), \
                    patch.object(report, "OUTPUT_FILE", output), \
                    patch.object(report, "active_symbols", return_value={"BTC/USD"}):
                storage.init_db()
                storage.save_signal({
                    "position_id": "btc-breakout",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "symbol": "BTC/USD",
                    "interval": "5m",
                    "direction": "long",
                    "strategy": "breakout",
                    "score": 82,
                    "entry_price": 100,
                    "target_1": 102,
                    "target_2": 104,
                    "invalidation_level": 98,
                    "evaluation_horizon_bars": 4,
                    "status": "closed",
                })
                storage.complete_signal({
                    "position_id": "btc-breakout",
                    "checked_at": "2026-01-01T00:20:00+00:00",
                    "symbol": "BTC/USD",
                    "interval": "5m",
                    "direction": "long",
                    "strategy": "breakout",
                    "analysis_correct": "yes",
                    "entry_price": 100,
                    "exit_price": 102,
                    "final_price": 102,
                    "bars_checked": 2,
                    "price_change_pct": 2,
                    "gross_return_pct": 2,
                    "net_return_pct": 1.8,
                })

                report.build_report()
                page = output.read_text(encoding="utf-8")

                self.assertIn("breakout", page)
                self.assertIn(">long<", page)

    def test_report_colors_bearish_and_bullish_scores_by_direction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "report.db"
            output = root / "index.html"
            with patch.object(storage, "DB_PATH", db_path), \
                    patch.object(report, "OUTPUT_DIR", root), \
                    patch.object(report, "OUTPUT_FILE", output), \
                    patch.object(report, "active_symbols", return_value={"BTC/USD"}):
                storage.init_db()
                storage.save_snapshot({
                    "date": "2026-01-01T00:00:00+00:00",
                    "symbol": "BTC/USD",
                    "interval": "5m",
                    "candle_time": 1,
                    "price": 100,
                    "bearish_score": 80,
                    "bullish_score": 72,
                    "signal": "Нет выраженного сигнала",
                    "confirmed": 1,
                    "rsi": 60,
                    "f_trend": 0.5,
                    "f_bull_trend": 0.3,
                    "reasons": "Тест",
                })

                report.build_report()
                page = output.read_text(encoding="utf-8")

                self.assertIn('style="color:#ff0000">Медвежий score: 80/100', page)
                self.assertNotIn("Бычий score: 72/100", page)
                self.assertEqual(page.count('class="plotly-graph-div"'), 2)
                self.assertIn('"barmode":"overlay"', page)

    def test_all_scores_use_white_yellow_red_gradient(self):
        self.assertEqual(report.score_color(0, 70), "#ffffff")
        self.assertEqual(report.score_color(35, 70), "#ffff00")
        self.assertEqual(report.score_color(70, 70), "#ff0000")
        self.assertEqual(report.score_color(80, 70), "#ff0000")
        self.assertEqual(report.score_color(65, 65), "#ff0000")

    def test_dashboard_color_thresholds_follow_alert_environment_settings(self):
        with patch.dict(
            os.environ,
            {"ALERT_THRESHOLD": "68", "BULLISH_ALERT_THRESHOLD": "62"},
        ):
            thresholds = report.score_alert_thresholds()

        self.assertEqual(thresholds["alert_threshold"], 68)
        self.assertEqual(thresholds["bullish_alert_threshold"], 62)

    def test_dashboard_shows_both_scores_when_displayed_values_are_equal(self):
        self.assertEqual(
            report.visible_scores(70.2, 70.4),
            [
                ("Медвежий score", 70.2, False),
                ("Бычий score", 70.4, True),
            ],
        )

    def test_factor_layers_draw_weaker_factor_after_stronger_factor(self):
        layers = report.factor_layers({
            "f_trend": 0.8,
            "f_bull_trend": 0.3,
            "f_momentum": 0.2,
            "f_bull_momentum": 0.7,
        })

        self.assertEqual(
            layers,
            [
                ("Тренд", 0.8, False),
                ("Тренд", 0.3, True),
                ("Импульс", 0.7, True),
                ("Импульс", 0.2, False),
            ],
        )

    def test_daily_risk_is_reserved_once_and_limit_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "execution.db"
            with patch.object(storage, "DB_PATH", db_path):
                storage.init_db()
                first = {
                    "signal_id": "signal-1",
                    "risk_day": "2026-03-03",
                    "created_at": "2026-03-03T00:00:00+00:00",
                    "updated_at": "2026-03-03T00:00:00+00:00",
                    "symbol": "BTC%2FUSD_LEVERAGE",
                    "environment": "demo",
                    "order_type": "MARKET",
                    "side": "SELL",
                    "quantity": 0.1,
                    "estimated_risk_usd": 1.0,
                    "entry_price": 100.0,
                    "stop_loss": 101.0,
                    "take_profit": 98.0,
                    "leverage": 2,
                    "status": "submitting",
                }

                self.assertEqual(storage.reserve_execution_order(first, 5), (True, "reserved"))
                self.assertFalse(storage.reserve_execution_order(first, 5)[0])
                second = {
                    **first,
                    "signal_id": "signal-2",
                    "estimated_risk_usd": 0.5,
                }
                self.assertTrue(storage.reserve_execution_order(second, 1.5)[0])
                third = {
                    **first,
                    "signal_id": "signal-3",
                    "estimated_risk_usd": 0.1,
                }
                self.assertFalse(storage.reserve_execution_order(third, 1.5)[0])
                self.assertEqual(storage.daily_execution_risk("2026-03-03"), 1.5)


if __name__ == "__main__":
    unittest.main()
