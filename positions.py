# -*- coding: utf-8 -*-
"""Сохранение сигналов и проверка, подтвердился ли сценарий понижения."""

from datetime import datetime, timezone
from typing import Dict, List

import pandas as pd

from indicators import klines_to_dataframe
from storage import (
    close_signal,
    get_open_signals,
    save_signal,
    save_signal_result,
)

INTERVAL_MINUTES = {
    "1m": 1, "5m": 5, "15m": 15, "30m": 30,
    "1h": 60, "4h": 240, "1d": 1440, "1w": 10080,
}


def save_position(
    symbol, signal, bearish_score, entry_price, support, resistance,
    expected_down_level, expected_up_level, stop_loss_level, take_profit_level,
    reasons, interval, evaluation_horizon_bars=12,
) -> Dict:
    now = datetime.now(timezone.utc)
    position = {
        "position_id": f"{symbol}_{interval}_{int(now.timestamp())}",
        "created_at": now.isoformat(),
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
    }
    save_signal(position)
    return position


def _evaluate_one(client, pos: Dict):
    horizon = int(pos.get("evaluation_horizon_bars") or 12)
    minutes = INTERVAL_MINUTES.get(pos["interval"], 60)

    klines = client.klines(symbol=pos["symbol"], interval=pos["interval"], limit=horizon + 5)
    df = klines_to_dataframe(klines)

    created = pd.to_datetime(pos["created_at"], utc=True)
    df = df[df["date"] > created - pd.Timedelta(minutes=minutes)].reset_index(drop=True)
    if df.empty:
        return None

    entry = float(pos["entry_price"])
    target = float(pos["expected_down_level"])
    stop = float(pos["stop_loss_level"])

    outcome, note = "pending", "Границы ещё не достигнуты"
    for _, c in df.iterrows():
        hit_down = c["low"] <= target
        hit_stop = c["high"] >= stop
        if hit_down and hit_stop:
            outcome = "no"
            note = "В одной свече достигнуты и цель, и отмена сценария (консервативно: ошибка)"
            break
        if hit_down:
            outcome, note = "yes", "Цена достигла нижней границы"
            break
        if hit_stop:
            outcome, note = "no", "Цена достигла уровня отмены сценария"
            break

    bars = len(df)
    if outcome == "pending" and bars >= horizon:
        outcome, note = "no", "Горизонт проверки истёк, нижняя граница не достигнута"

    final_price = float(df["close"].iloc[-1])
    result = {
        "position_id": pos["position_id"],
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "symbol": pos["symbol"],
        "interval": pos["interval"],
        "analysis_correct": outcome,
        "entry_price": entry,
        "lowest_price": float(df["low"].min()),
        "highest_price": float(df["high"].max()),
        "final_price": final_price,
        "price_change_pct": (final_price / entry - 1) * 100,
        "bars_checked": bars,
        "result_note": note,
    }
    return result


def evaluate_open_positions(client) -> List[Dict]:
    """Проверяет открытые сигналы. Завершённые пишет в signal_results и закрывает."""
    finished = []
    for pos in get_open_signals():
        try:
            result = _evaluate_one(client, pos)
        except Exception as error:
            print(f"Ошибка проверки {pos['position_id']}: {error}")
            continue
        if result is None or result["analysis_correct"] == "pending":
            continue
        save_signal_result(result)
        close_signal(pos["position_id"], "closed")
        finished.append(result)
    return finished
