# -*- coding: utf-8 -*-
"""
Dzengi Bearish Monitor.

Анализирует данные Dzengi, сигнализирует о возможном понижении,
сохраняет всё в SQLite (monitor.db) и проверяет прошлые сигналы.

Запуск:
    python monitor.py          # бесконечный цикл (Ctrl+C для остановки)
    RUN_ONCE=true python monitor.py   # один проход (для GitHub Actions)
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
from indicators import analyze_symbol, klines_to_dataframe
from positions import evaluate_open_positions, save_position
from report import build_report
from storage import (
    has_open_signal,
    init_db,
    load_snapshots,
    performance_report,
    save_klines,
    save_snapshot,
)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
CHARTS_DIR = BASE_DIR / "charts"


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


def make_chart(symbol: str) -> None:
    df = load_snapshots(symbol)
    if df.empty:
        return

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    df["created_at"] = df["created_at"].astype("datetime64[ns, UTC]") if False else df["created_at"]
    CHARTS_DIR.mkdir(exist_ok=True)
    name = unquote(symbol).replace("/", "_")

    fig, ax1 = plt.subplots(figsize=(12, 6))
    ax1.plot(range(len(df)), df["price"], color="#1f77b4", linewidth=1.5)
    ax1.set_ylabel("Цена")
    ax1.grid(True, alpha=0.25)

    ax2 = ax1.twinx()
    ax2.plot(range(len(df)), df["bearish_score"], color="#d62728", linewidth=1.8)
    ax2.set_ylabel("Bearish score")
    ax2.set_ylim(0, 100)

    plt.title(f"{unquote(symbol)}: цена и риск понижения")
    fig.tight_layout()
    fig.savefig(CHARTS_DIR / f"{name}.png", dpi=140)
    plt.close(fig)


def analyze(client: DzengiClient, symbol: str, settings: dict):
    klines = client.klines(symbol=symbol, interval=settings["interval"], limit=settings["limit"])
    save_klines(symbol, settings["interval"], klines)

    df = klines_to_dataframe(klines)
    order_book = client.order_book(symbol, limit=100)
    ticker = client.ticker_24h(symbol)

    result = analyze_symbol(df, order_book, ticker, settings)
    result["symbol"] = symbol
    result["date"] = datetime.now(timezone.utc).isoformat()
    result["interval"] = settings["interval"]
    return result


def run_cycle(client, symbols, settings, threshold, horizon):
    telegram_enabled = settings.get("telegram_enabled", True)

    for symbol in symbols:
        try:
            result = analyze(client, symbol, settings)
            result["signal"] = signal_label(result["bearish_score"], threshold)
            save_snapshot(result)

            print(
                f"{result['date']} | {unquote(symbol)} | цена {result['price']:.6g} | "
                f"score {result['bearish_score']:.0f} | {result['signal']}"
            )
            print(
                f"  Поддержка {result['support']:.6g} | Сопротивление {result['resistance']:.6g} | "
                f"Нижняя граница {result['expected_down_level']:.6g} | "
                f"Верхняя граница {result['expected_up_level']:.6g} | "
                f"Отмена сценария {result['stop_loss_level']:.6g}"
            )
            print(f"  Причины: {result['reasons']}\n")

            if result["bearish_score"] >= threshold * 0.7 and not has_open_signal(symbol):
                save_position(
                    symbol=symbol,
                    signal=result["signal"],
                    bearish_score=result["bearish_score"],
                    entry_price=result["price"],
                    support=result["support"],
                    resistance=result["resistance"],
                    expected_down_level=result["expected_down_level"],
                    expected_up_level=result["expected_up_level"],
                    stop_loss_level=result["stop_loss_level"],
                    take_profit_level=result["take_profit_level"],
                    reasons=result["reasons"],
                    interval=result["interval"],
                    evaluation_horizon_bars=horizon,
                )

            if telegram_enabled and result["bearish_score"] >= threshold:
                send_telegram(format_alert(unquote(symbol), result))

        except Exception as error:
            print(f"Ошибка анализа {symbol}: {error}")

    try:
        finished = evaluate_open_positions(client)
        for r in finished:
            print(
                f"Проверка сигнала {unquote(r['symbol'])}: {r['analysis_correct']} | "
                f"изменение {r['price_change_pct']:.2f}% | {r['result_note']}"
            )
        report = performance_report()
        print(
            f"Точность завершённых сигналов: {report['accuracy']}% "
            f"({report['correct']} верных из {report['correct'] + report['incorrect']})"
        )
    except Exception as error:
        print(f"Ошибка проверки позиций: {error}")

    for symbol in symbols:
        try:
            make_chart(symbol)
        except Exception as error:
            print(f"Ошибка графика {symbol}: {error}")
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
