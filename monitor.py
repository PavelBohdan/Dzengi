# -*- coding: utf-8 -*-
"""
Dzengi Bearish Monitor (v2).

Запуск:
    python monitor.py                 # бесконечный цикл (Ctrl+C для остановки)
    RUN_ONCE=true python monitor.py   # один проход (GitHub Actions)
"""

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from dotenv import load_dotenv

from alerts import format_alert, send_telegram
from dzengi_client import DzengiClient
from indicators import (
    analyze_symbol,
    closed_rows,
    finalize_score,
    klines_to_dataframe,
    market_context,
)
from positions import evaluate_open_positions, save_position
from report import build_report
from storage import (
    has_open_signal,
    init_db,
    performance_report,
    recent_book_imbalances,
    save_klines,
    save_snapshot,
)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"


def env(name, default=None):
    """Пустая переменная (например, пустой GitHub Secret) = значение по умолчанию."""
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else value.strip()


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def signal_label(score: float, threshold: float) -> str:
    if score >= threshold:
        return "ВЫСОКИЙ РИСК ПОНИЖЕНИЯ"
    if score >= threshold * 0.7:
        return "УМЕРЕННЫЙ РИСК"
    return "НЕТ ВЫРАЖЕННОГО СИГНАЛА"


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
    result["symbol"] = symbol
    result["date"] = datetime.now(timezone.utc).isoformat()
    result["interval"] = interval
    return result


def run_cycle(client, symbols, settings, threshold, horizon):
    results = []
    for symbol in symbols:
        try:
            results.append(collect(client, symbol, settings))
        except Exception as error:
            print(f"Ошибка анализа {symbol}: {error}")

    context = market_context(results, settings)

    for r in results:
        finalize_score(r, context)
        r["signal"] = signal_label(r["bearish_score"], threshold)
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

        if r["bearish_score"] >= threshold and r["confirmed"] and not has_open_signal(r["symbol"]):
            save_position(r, horizon, settings)
            print(f"  >>> Открыт сигнал по {name}\n")
            if settings.get("telegram_enabled", True):
                send_telegram(format_alert(name, r))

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
        build_report()
    except Exception as error:
        print(f"Ошибка генерации HTML-отчёта: {error}")


def main():
    load_dotenv(BASE_DIR / ".env")
    settings = load_config()

    settings["interval"] = env("DZENGI_INTERVAL", settings.get("interval", "1h"))
    settings["limit"] = int(env("DZENGI_LIMIT", settings.get("limit", 300)))

    raw_symbols = env("DZENGI_SYMBOLS", "")
    symbols = [s.strip() for s in raw_symbols.split(",") if s.strip()] or settings.get("symbols", [])
    if not symbols:
        raise ValueError("Не заданы символы: заполни DZENGI_SYMBOLS в .env")

    threshold = float(env("ALERT_THRESHOLD", settings.get("alert_threshold", 65)))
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
    client = DzengiClient()

    print("Проверка соединения с Dzengi...")
    print(f"Серверное время: {client.server_time()}")
    print(f"Символы: {symbols} | интервал: {settings['interval']} | режим: {'один проход' if run_once else 'цикл'}\n")

    while True:
        run_cycle(client, symbols, settings, threshold, horizon)
        if run_once:
            break
        time.sleep(sleep_seconds)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nМониторинг остановлен пользователем.")
