"""
Dzengi Bearish Monitor (v2).

Запуск:
    python monitor.py                 # бесконечный цикл (Ctrl+C для остановки)
    RUN_ONCE=true python monitor.py   # один проход (GitHub Actions)
"""

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from dotenv import load_dotenv

from alerts import format_alert, format_directional_alert, send_telegram
from dzengi_client import DEFAULT_BASE_URL, DEMO_BASE_URL, DzengiClient
from indicators import (
    analyze_symbol,
    analyze_bullish,
    bullish_candidates,
    closed_rows,
    finalize_bullish_score,
    finalize_score,
    klines_to_dataframe,
    market_bullish_context,
    market_context,
)
from positions import evaluate_open_positions, save_position
from report import build_report
from storage import (
    has_open_signal,
    has_signal,
    init_db,
    performance_report,
    recent_book_imbalances,
    save_klines,
    save_snapshot,
)
from trading import execute_signal, sync_execution_trades

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
logger = logging.getLogger(__name__)


def env(name, default=None):
    """Пустая переменная (например, пустой GitHub Secret) = значение по умолчанию."""
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else value.strip()


def env_bool(name, default=False):
    value = env(name, None)
    if value is None:
        return default
    normalized = value.lower()
    if normalized in ("1", "true", "yes", "on"):
        return True
    if normalized in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be true or false")


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def signal_label(score: float, threshold: float) -> str:
    if score >= threshold:
        return "ВЫСОКИЙ РИСК ПОНИЖЕНИЯ"
    if score >= threshold * 0.7:
        return "УМЕРЕННЫЙ РИСК"
    return "НЕТ ВЫРАЖЕННОГО СИГНАЛА"


HIGHER_INTERVALS = {
    "1m": "5m", "5m": "15m", "15m": "1h", "30m": "4h",
    "1h": "4h", "4h": "1d", "1d": "1w",
}


def collect(client: DzengiClient, symbol: str, settings: dict) -> dict:
    interval = settings["interval"]
    klines = client.klines(symbol=symbol, interval=interval, limit=settings["limit"])

    rows = closed_rows(klines, interval)      # только закрытые свечи
    save_klines(symbol, interval, rows)
    df = klines_to_dataframe(rows)

    order_book = client.order_book(symbol, limit=100)
    ticker = client.ticker_24h(symbol)
    recent = recent_book_imbalances(symbol, int(settings.get("book_smoothing_snapshots", 2)))

    result = analyze_symbol(df, order_book, ticker, settings, recent)
    result.update(analyze_bullish(df, result, settings))
    higher_interval = (
        settings.get("strategy_context_interval")
        or HIGHER_INTERVALS.get(interval)
    )
    higher_df = None
    if higher_interval and higher_interval != interval:
        try:
            higher_rows = closed_rows(
                client.klines(
                    symbol=symbol,
                    interval=higher_interval,
                    limit=int(settings.get("strategy_context_limit", 300)),
                ),
                higher_interval,
            )
            if higher_rows:
                higher_df = klines_to_dataframe(higher_rows)
        except Exception:
            logger.exception(
                "Не удалось получить старший таймфрейм %s для %s; "
                "breakout/pullback-кандидаты будут пропущены",
                higher_interval,
                symbol,
            )
    result["symbol"] = symbol
    result["date"] = datetime.now(timezone.utc).isoformat()
    result["interval"] = interval
    result["_df"] = df
    result["_higher_df"] = higher_df
    return result


def run_cycle(client, symbols, settings, threshold, horizon):
    results = []
    for symbol in symbols:
        try:
            results.append(collect(client, symbol, settings))
        except Exception as error:
            logger.exception("Ошибка анализа символа %s: %s", symbol, error)

    context = market_context(results, settings)
    bullish_context = market_bullish_context(results, settings)

    for r in results:
        finalize_score(r, context)
        finalize_bullish_score(r, bullish_context)
        r["signal"] = signal_label(r["bearish_score"], threshold)
        higher_df = r.pop("_higher_df", None)
        candidates = bullish_candidates(r["_df"], higher_df, r, settings) if "_df" in r else []
        r["breakout_score"] = next(
            (item["score"] for item in candidates if item["strategy"] == "breakout"), None
        )
        r["pullback_score"] = next(
            (item["score"] for item in candidates if item["strategy"] == "pullback"), None
        )
        save_snapshot(r)

        name = unquote(r["symbol"])
        print(
            f"{r['date']} | {name} | цена {r['price']:.6g} | score {r['bearish_score']:.0f} "
            f"(core {r['core_score']:.0f}) | {r['signal']} | подтверждён: {bool(r['confirmed'])}"
        )
        print(
            f"  Поддержка {r['support']:.6g} | Сопротивление {r['resistance']:.6g} | "
            f"Цель 1 {r['target_1']:.6g} | Цель 2 {r['target_2']:.6g} | "
            f"Отмена {r['invalidation_level']:.6g}"
        )
        print(f"  Причины: {r['reasons']}\n")

        if (
            r["bearish_score"] >= threshold
            and r["confirmed"]
            and not has_open_signal(r["symbol"], "short", "bearish_score")
            and not has_signal(
                r["symbol"], r["interval"], r["candle_time"], "short", "bearish_score"
            )
        ):
            short_candidate = {
                **r,
                "direction": "short",
                "strategy": "bearish_score",
                "score": r["bearish_score"],
            }
            position = save_position(short_candidate, horizon, settings)
            print(f"  >>> Открыт сигнал по {name}\n")
            if settings.get("telegram_enabled", True):
                send_telegram(format_alert(name, r))
            if settings.get("auto_trading_enabled"):
                try:
                    execution = execute_signal(client, position, r, settings)
                    print(
                        f"  >>> Авто-ордер: {execution['status']} "
                        f"{execution.get('reason') or execution.get('order_id') or ''}"
                    )
                except Exception as error:
                    print(f"  Ошибка авто-исполнения {name}: {error}")

        for candidate in candidates:
            candidate.update({
                "symbol": r["symbol"],
                "interval": r["interval"],
                "rsi": r["rsi"],
                "change_24h": r["change_24h"],
                "book_imbalance": r["book_imbalance"],
            })
            if has_open_signal(
                candidate["symbol"], candidate["direction"], candidate["strategy"]
            ) or has_signal(
                candidate["symbol"],
                candidate["interval"],
                candidate["candle_time"],
                candidate["direction"],
                candidate["strategy"],
            ):
                continue
            position = save_position(candidate, horizon, settings)
            print(
                f"  >>> Бычий сигнал {candidate['strategy']} по {name}: "
                f"score {candidate['score']:.0f}/100"
            )
            if settings.get("telegram_enabled", True):
                send_telegram(format_directional_alert(name, candidate))

    try:
        for res in evaluate_open_positions(client):
            print(
                f"Проверка сигнала {unquote(res['symbol'])}: {res['analysis_correct']} | "
                f"изменение {res['price_change_pct']:.2f}% | {res['result_note']}"
            )
        rep = performance_report()
        print(
            f"Итоги: целей {rep['yes']}, стопов {rep['no']}, "
            f"без исхода {rep['timeout']}, неоднозначных {rep['ambiguous']} | "
            f"доля целей {rep['win_rate']}%"
        )
    except Exception as error:
        print(f"Ошибка проверки позиций: {error}")

    try:
        synced = sync_execution_trades(client)
        if synced:
            print(f"Сверено биржевых сделок бота: {synced}")
    except Exception as error:
        print(f"Ошибка синхронизации сделок бота: {error}")

    try:
        logger.info("Начинаю генерацию HTML-отчёта")
        build_report()
        logger.info("Генерация HTML-отчёта завершена")
    except Exception as error:
        logger.exception("Ошибка генерации HTML-отчёта: %s", error)


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    load_dotenv(BASE_DIR / ".env")
    settings = load_config()

    settings["interval"] = env("DZENGI_INTERVAL", settings.get("interval", "1h"))
    settings["limit"] = int(env("DZENGI_LIMIT", settings.get("limit", 300)))
    settings["alert_threshold"] = float(env("ALERT_THRESHOLD", settings.get("alert_threshold", 65)))
    settings["bullish_alert_threshold"] = float(
        env("BULLISH_ALERT_THRESHOLD", settings.get("bullish_alert_threshold", 65))
    )
    settings["breakout_alert_threshold"] = float(
        env("BREAKOUT_ALERT_THRESHOLD", settings.get("breakout_alert_threshold", 70))
    )
    settings["pullback_alert_threshold"] = float(
        env("PULLBACK_ALERT_THRESHOLD", settings.get("pullback_alert_threshold", 70))
    )
    settings["auto_trading_enabled"] = env_bool("AUTO_TRADING_ENABLED", False)
    settings["trading_mode"] = env("DZENGI_TRADING_MODE", settings.get("trading_mode", "demo")).lower()
    settings["allow_live_trading"] = env_bool("ALLOW_LIVE_TRADING", False)
    settings["leverage_order_semantics_confirmed"] = env_bool(
        "LEVERAGE_ORDER_SEMANTICS_CONFIRMED", False
    )
    settings["live_trading_confirmation"] = env("LIVE_TRADING_CONFIRMATION", "")
    for key, env_name in (
        ("max_risk_per_trade_usd", "MAX_RISK_PER_TRADE_USD"),
        ("max_daily_risk_usd", "MAX_DAILY_RISK_USD"),
        ("max_order_deviation_pct", "MAX_ORDER_DEVIATION_PCT"),
    ):
        settings[key] = float(env(env_name, settings.get(key)))

    raw_symbols = env("DZENGI_SYMBOLS", "")
    symbols = [s.strip() for s in raw_symbols.split(",") if s.strip()] or settings.get("symbols", [])
    if not symbols:
        raise ValueError("Не заданы символы: заполни DZENGI_SYMBOLS в .env")

    threshold = settings["alert_threshold"]
    for key, env_name in (
        ("commission_pct_per_side", "COMMISSION_PCT_PER_SIDE"),
        ("slippage_pct", "SLIPPAGE_PCT"),
    ):
        value = env(env_name, settings.get(key))
        settings[key] = float(value) if value is not None else None
        if settings[key] is not None and settings[key] < 0:
            raise ValueError(f"{env_name} не может быть отрицательным")
    if settings["slippage_pct"] is not None and settings["slippage_pct"] >= 100:
        raise ValueError("SLIPPAGE_PCT должен быть меньше 100")
    horizon = int(settings.get("evaluation_horizon_bars", 12))
    sleep_seconds = int(env("CHECK_INTERVAL_SECONDS", settings.get("check_interval_seconds", 300)))
    run_once = str(env("RUN_ONCE", settings.get("run_once", False))).lower() in ("1", "true", "yes")

    init_db()
    default_base_url = DEFAULT_BASE_URL
    if settings["auto_trading_enabled"] and settings["trading_mode"] == "demo":
        default_base_url = DEMO_BASE_URL
    client = DzengiClient(base_url=env("DZENGI_BASE_URL", default_base_url))

    print("Проверка соединения с Dzengi...")
    print(f"Серверное время: {client.sync_server_time()}")
    print(f"Символы: {symbols} | интервал: {settings['interval']} | режим: {'один проход' if run_once else 'цикл'}\n")

    cycle_number = 0
    while True:
        cycle_number += 1
        cycle_started = time.monotonic()
        logger.info("Цикл #%d начат", cycle_number)
        try:
            run_cycle(client, symbols, settings, threshold, horizon)
        except Exception:
            logger.exception("Цикл #%d завершился с необработанной ошибкой", cycle_number)
            raise
        logger.info(
            "Цикл #%d завершён за %.1f сек.",
            cycle_number,
            time.monotonic() - cycle_started,
        )
        if run_once:
            break
        logger.info("Следующий цикл через %d сек.", sleep_seconds)
        time.sleep(sleep_seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nМониторинг остановлен пользователем.")
