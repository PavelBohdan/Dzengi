# -*- coding: utf-8 -*-
"""
Dzengi Bearish Monitor.

Инструмент анализирует данные торговой площадки Dzengi, сигнализирует
о возможном понижении и сохраняет торговые позиции для последующей
проверки: сработал ли анализ правильно.

Запуск:
    python monitor.py
"""

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from alerts import format_alert, send_telegram
from dzengi_client import DzengiClient
from indicators import analyze_symbol, klines_to_dataframe
from positions import (
    evaluate_open_positions,
    performance_report,
    save_position,
)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
HISTORY_PATH = BASE_DIR / "history.csv"
CHART_PATH = BASE_DIR / "bearish_chart.png"


def load_env():
    load_dotenv(BASE_DIR / ".env")


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def env_symbols():
    raw = os.getenv("DZENGI_SYMBOLS", "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def save_history(rows):
    if not rows:
        return

    new = pd.DataFrame(rows)

    if HISTORY_PATH.exists():
        old = pd.read_csv(HISTORY_PATH)
        combined = pd.concat([old, new], ignore_index=True)
    else:
        combined = new

    combined.to_csv(HISTORY_PATH, index=False)


def make_chart(history, symbol):
    if history.empty:
        return

    import matplotlib.pyplot as plt

    symbol_history = history[history["symbol"] == symbol].copy()
    if symbol_history.empty:
        return

    symbol_history["date"] = pd.to_datetime(
        symbol_history["date"], utc=True, errors="coerce"
    )
    symbol_history = symbol_history.dropna(subset=["date"]).sort_values("date")

    fig, ax1 = plt.subplots(figsize=(12, 6))
    ax1.plot(
        symbol_history["date"],
        symbol_history["price"],
        color="#1f77b4",
        linewidth=1.5,
        label="Цена"
    )
    ax1.set_ylabel("Цена")
    ax1.grid(True, alpha=0.25)

    ax2 = ax1.twinx()
    ax2.plot(
        symbol_history["date"],
        symbol_history["bearish_score"],
        color="#d62728",
        linewidth=1.8,
        label="Bearish score"
    )
    ax2.set_ylabel("Bearish score")
    ax2.set_ylim(0, 100)

    plt.title(f"{symbol}: цена и риск понижения")
    fig.tight_layout()
    fig.savefig(CHART_PATH, dpi=140)
    plt.close(fig)


def analyze(client: DzengiClient, symbol: str, settings: dict):
    klines = client.klines(
        symbol=symbol,
        interval=settings["interval"],
        limit=settings["limit"],
    )

    df = klines_to_dataframe(klines)
    order_book = client.order_book(symbol, limit=100)
    ticker = client.ticker_24h(symbol)

    result = analyze_symbol(df, order_book, ticker, settings)
    result["symbol"] = symbol
    result["date"] = datetime.now(timezone.utc).isoformat()
    result["interval"] = settings["interval"]
    return result


def signal_label(score: float, threshold: float) -> str:
    if score >= threshold:
        return "ВЫСОКИЙ РИСК ПОНИЖЕНИЯ"
    if score >= threshold * 0.7:
        return "УМЕРЕННЫЙ РИСК"
    return "НЕТ ВЫРАЖЕННОГО СИГНАЛА"


def main():
    load_env()
    settings = load_config()

    symbols = env_symbols() or settings.get("symbols", [])
    if not symbols:
        raise ValueError("Не заданы символы: заполни DZENGI_SYMBOLS в .env")

    client = DzengiClient()

    print("Проверка соединения с Dzengi...")
    server_time = client.server_time()
    print(f"Соединение установлено. Серверное время: {server_time}")

    alert_threshold = float(
        os.getenv("ALERT_THRESHOLD", settings.get("alert_threshold", 65))
    )

    evaluation_horizon_bars = int(
        settings.get("evaluation_horizon_bars", 12)
    )

    while True:
        rows = []

        for symbol in symbols:
            try:
                result = analyze(client, symbol, settings)
                result["signal"] = signal_label(
                    result["bearish_score"], alert_threshold
                )
                rows.append(result)

                print(
                    f"{result['date']} | {symbol} | цена {result['price']:.6g} | "
                    f"score {result['bearish_score']:.0f} | {result['signal']}"
                )

                print(
                    f"Поддержка {result['support']:.6g} | "
                    f"Сопротивление {result['resistance']:.6g} | "
                    f"Нижняя граница {result['expected_down_level']:.6g} | "
                    f"Верхняя граница {result['expected_up_level']:.6g}"
                )

                print(f"Причины: {result['reasons']}\n")

                # Сохраняем позицию только при значимом сигнале
                if result["bearish_score"] >= alert_threshold * 0.7:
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
                        evaluation_horizon_bars=evaluation_horizon_bars,
                    )

                if result["bearish_score"] >= alert_threshold:
                    send_telegram(format_alert(symbol, result))

            except Exception as error:
                print(f"Ошибка анализа {symbol}: {error}")

        if settings.get("save_history", True):
            save_history(rows)

        # Проверяем ранее сохранённые сигналы
        try:
            evaluations = evaluate_open_positions(
                client=client,
                settings=settings,
                evaluation_horizon_bars=evaluation_horizon_bars,
            )

            if not evaluations.empty:
                print("\nПроверка прошлых сигналов:")
                for _, row in evaluations.iterrows():
                    print(
                        f"{row['symbol']} | {row['analysis_correct']} | "
                        f"изменение {row['price_change_pct']:.2f}% | "
                        f"{row['result_note']}"
                    )

            report = performance_report()
            print(
                f"\nТочность прошлых завершённых сигналов: "
                f"{report['accuracy']}% "
                f"({report['correct']} верных из {report['correct'] + report['incorrect']})"
            )

        except Exception as error:
            print(f"Ошибка проверки позиций: {error}")

        for symbol in symbols:
            try:
                make_chart(pd.read_csv(HISTORY_PATH), symbol)
            except Exception:
                pass

        check_interval = int(
            os.getenv(
                "CHECK_INTERVAL_SECONDS",
                settings.get("check_interval_seconds", 300)
            )
        )

        time.sleep(check_interval)


if __name__ == "__main__":
    main()