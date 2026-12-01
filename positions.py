# -*- coding: utf-8 -*-
"""
Журнал торговых позиций и оценка качества сигналов.

Инструмент сохраняет:
- сигнал анализа;
- цену в момент сигнала;
- предполагаемые границы;
- stop loss и take profit;
- фактическую цену позже;
- результат: сигнал оказался верным, ошибочным или ещё не завершён.
"""

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

import pandas as pd

POSITIONS_PATH = Path(__file__).resolve().parent / "positions.csv"
EVALUATIONS_PATH = Path(__file__).resolve().parent / "signal_results.csv"


def save_position(
    symbol: str,
    signal: str,
    bearish_score: float,
    entry_price: float,
    support: float,
    resistance: float,
    expected_down_level: float,
    expected_up_level: float,
    stop_loss_level: float,
    take_profit_level: float,
    reasons: str,
    interval: str,
    evaluation_horizon_bars: int = 12,
) -> Dict:
    row = {
        "position_id": f"{symbol}_{int(datetime.now(timezone.utc).timestamp())}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "symbol": symbol,
        "interval": interval,
        "signal": signal,
        "bearish_score": bearish_score,
        "entry_price": entry_price,
        "support": support,
        "resistance": resistance,
        "expected_down_level": expected_down_level,
        "expected_up_level": expected_up_level,
        "stop_loss_level": stop_loss_level,
        "take_profit_level": take_profit_level,
        "reasons": reasons,
        "evaluation_horizon_bars": evaluation_horizon_bars,
        "status": "open",
        "checked_at": "",
        "lowest_price": "",
        "highest_price": "",
        "final_price": "",
        "price_change_pct": "",
        "hit_stop_loss": False,
        "hit_take_profit": False,
        "reached_down_level": False,
        "reached_up_level": False,
        "analysis_correct": "",
        "result_note": ""
    }

    new = pd.DataFrame([row])

    if POSITIONS_PATH.exists():
        old = pd.read_csv(POSITIONS_PATH)
        combined = pd.concat([old, new], ignore_index=True)
    else:
        combined = new

    combined.to_csv(POSITIONS_PATH, index=False)
    return row


def evaluate_open_positions(
    client,
    settings: dict,
    evaluation_horizon_bars: Optional[int] = None,
):
    """
    Проверяет открытые позиции по актуальным данным Dzengi.

    Логика:
    - если цена достигла expected_down_level или stop loss, сигнал считается верным;
    - если цена достигла expected_up_level или take profit, сигнал считается ошибочным;
    - если ничего не произошло, позиция остаётся открытой.
    """

    if not POSITIONS_PATH.exists():
        return pd.DataFrame()

    positions = pd.read_csv(POSITIONS_PATH)

    if positions.empty:
        return pd.DataFrame()

    open_positions = positions[positions["status"] == "open"].copy()

    if open_positions.empty:
        return pd.DataFrame()

    results = []

    for _, position in open_positions.iterrows():
        symbol = position["symbol"]
        horizon = int(
            evaluation_horizon_bars
            or position.get("evaluation_horizon_bars", 12)
        )

        try:
            klines = client.klines(
                symbol=symbol,
                interval=position["interval"],
                limit=horizon + 1,
            )
        except Exception as error:
            results.append({
                "position_id": position["position_id"],
                "symbol": symbol,
                "status": "error",
                "result_note": f"Не удалось получить свечи: {error}"
            })
            continue

        if not klines:
            continue

        df = klines_to_dataframe_local(klines)
        if df.empty:
            continue

        created_at = pd.to_datetime(position["created_at"], utc=True, errors="coerce")
        df = df[df["date"] >= created_at]

        if df.empty:
            continue

        entry_price = float(position["entry_price"])
        lowest_price = float(df["low"].min())
        highest_price = float(df["high"].max())
        final_price = float(df["close"].iloc[-1])
        price_change_pct = (final_price / entry_price - 1) * 100

        expected_down = float(position["expected_down_level"])
        expected_up = float(position["expected_up_level"])
        stop_loss = float(position["stop_loss_level"])
        take_profit = float(position["take_profit_level"])

        reached_down = lowest_price <= expected_down
        reached_up = highest_price >= expected_up
        hit_stop = lowest_price <= stop_loss
        hit_take_profit = highest_price >= take_profit

        if hit_stop or reached_down:
            analysis_correct = "yes"
            status = "closed"
            note = "Цена достигла нижней границы или stop loss"
        elif hit_take_profit or reached_up:
            analysis_correct = "no"
            status = "closed"
            note = "Цена достигла верхней границы или take profit"
        else:
            analysis_correct = "pending"
            status = "open"
            note = "Границы ещё не достигнуты"

        result = {
            "position_id": position["position_id"],
            "created_at": position["created_at"],
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "symbol": symbol,
            "interval": position["interval"],
            "signal": position["signal"],
            "bearish_score": position["bearish_score"],
            "entry_price": entry_price,
            "lowest_price": lowest_price,
            "highest_price": highest_price,
            "final_price": final_price,
            "price_change_pct": price_change_pct,
            "expected_down_level": expected_down,
            "expected_up_level": expected_up,
            "stop_loss_level": stop_loss,
            "take_profit_level": take_profit_level if False else take_profit,
            "hit_stop_loss": hit_stop,
            "hit_take_profit": hit_take_profit,
            "reached_down_level": reached_down,
            "reached_up_level": reached_up,
            "analysis_correct": analysis_correct,
            "status": status,
            "result_note": note
        }

        results.append(result)

        mask = positions["position_id"] == position["position_id"]
        for key in [
            "checked_at", "lowest_price", "highest_price", "final_price",
            "price_change_pct", "hit_stop_loss", "hit_take_profit",
            "reached_down_level", "reached_up_level",
            "analysis_correct", "status", "result_note"
        ]:
            positions.loc[mask, key] = result[key]

    positions.to_csv(POSITIONS_PATH, index=False)

    if results:
        new_results = pd.DataFrame(results)
        if EVALUATIONS_PATH.exists():
            old_results = pd.read_csv(EVALUATIONS_PATH)
            all_results = pd.concat([old_results, new_results], ignore_index=True)
        else:
            all_results = new_results
        all_results.to_csv(EVALUATIONS_PATH, index=False)

    return pd.DataFrame(results)


def klines_to_dataframe_local(rows):
    columns = [
        "open_time", "open", "high", "low", "close",
        "volume", "close_time", "quote_volume", "trades",
        "taker_buy_base", "taker_buy_quote", "ignore"
    ]

    df = pd.DataFrame(rows, columns=columns[: len(rows[0])] if rows else columns)

    if "close_time" not in df.columns:
        df["close_time"] = None
    if "quote_volume" not in df.columns:
        df["quote_volume"] = df["volume"]
    if "trades" not in df.columns:
        df["trades"] = 0

    for col in ["open", "high", "low", "close", "volume", "quote_volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df["date"] = pd.to_datetime(df["open_time"], unit="ms", utc=True, errors="coerce")
    return df.sort_values("date").reset_index(drop=True)


def performance_report():
    if not EVALUATIONS_PATH.exists():
        return {
            "total_checked": 0,
            "correct": 0,
            "incorrect": 0,
            "pending": 0,
            "accuracy": 0.0
        }

    df = pd.read_csv(EVALUATIONS_PATH)

    if df.empty:
        return {
            "total_checked": 0,
            "correct": 0,
            "incorrect": 0,
            "pending": 0,
            "accuracy": 0.0
        }

    correct = int((df["analysis_correct"] == "yes").sum())
    incorrect = int((df["analysis_correct"] == "no").sum())
    pending = int((df["analysis_correct"] == "pending").sum())
    total = correct + incorrect

    accuracy = correct / total * 100 if total else 0.0

    return {
        "total_checked": len(df),
        "correct": correct,
        "incorrect": incorrect,
        "pending": pending,
        "accuracy": round(accuracy, 2)
    }
