# -*- coding: utf-8 -*-
"""Сохранение сигналов и честная проверка результата по закрытым свечам."""

from datetime import datetime, timezone
from typing import Dict, List, Optional

from indicators import closed_rows, klines_to_dataframe
from storage import close_signal, get_open_signals, save_signal, save_signal_result


def save_position(result: Dict, horizon: int) -> Dict:
    position = {
        "position_id": f"{result['symbol']}_{result['interval']}_{result['candle_time']}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "symbol": result["symbol"],
        "interval": result["interval"],
        "candle_time": result["candle_time"],
        "signal": result["signal"],
        "bearish_score": result["bearish_score"],
        "entry_price": result["price"],
        "support": result["support"],
        "resistance": result["resistance"],
        "target_1": result["target_1"],
        "target_2": result["target_2"],
        "invalidation_level": result["invalidation_level"],
        "reasons": result["reasons"],
        "evaluation_horizon_bars": horizon,
        "status": "open",
    }
    save_signal(position)
    return position


def _evaluate_one(client, pos: Dict) -> Optional[Dict]:
    horizon = int(pos.get("evaluation_horizon_bars") or 12)
    signal_candle = int(pos["candle_time"])

    klines = client.klines(
        symbol=pos["symbol"], interval=pos["interval"],
        limit=horizon + 3, start_time=signal_candle + 1,
    )
    rows = closed_rows(klines, pos["interval"])
    if not rows:
        return None

    df = klines_to_dataframe(rows)
    # Только закрытые свечи СТРОГО после свечи сигнала, не больше горизонта
    df = df[df["open_time"] > signal_candle].head(horizon).reset_index(drop=True)
    if df.empty:
        return None

    entry = float(pos["entry_price"])
    target_1 = float(pos["target_1"])
    target_2 = float(pos["target_2"])
    invalidation = float(pos["invalidation_level"])

    outcome, event_idx, note = None, None, ""
    for i, c in df.iterrows():
        hit_t, hit_s = c["low"] <= target_1, c["high"] >= invalidation
        if hit_t and hit_s:
            outcome, event_idx = "ambiguous", i
            note = "Цель и отмена в одной свече: порядок неизвестен, в точность не входит"
            break
        if hit_t:
            outcome, event_idx, note = "yes", i, "Цена достигла цели 1 до отмены сценария"
            break
        if hit_s:
            outcome, event_idx, note = "no", i, "Цена достигла уровня отмены до цели 1"
            break

    if outcome is None:
        if len(df) < horizon:
            return None  # ещё pending
        outcome, note = "timeout", "За горизонт цель 1 и отмена не достигнуты"

    sub = df.iloc[: event_idx + 1] if event_idx is not None else df
    low, high = float(sub["low"].min()), float(sub["high"].max())
    final_price = float(sub["close"].iloc[-1])

    return {
        "position_id": pos["position_id"],
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "symbol": pos["symbol"],
        "interval": pos["interval"],
        "analysis_correct": outcome,
        "entry_price": entry,
        "lowest_price": low,
        "highest_price": high,
        "final_price": final_price,
        "price_change_pct": (final_price / entry - 1) * 100,
        "bars_checked": len(df),
        "bars_to_event": (event_idx + 1) if event_idx is not None else None,
        "max_drop_pct": (entry - low) / entry * 100,
        "max_rise_pct": (high - entry) / entry * 100,
        "hit_target_2": int(outcome == "yes" and low <= target_2),
        "result_note": note,
    }


def evaluate_open_positions(client) -> List[Dict]:
    finished = []
    for pos in get_open_signals():
        if pos.get("candle_time") is None or pos.get("target_1") is None:
            close_signal(pos["position_id"], "legacy")  # сигнал старого формата
            continue
        try:
            result = _evaluate_one(client, pos)
        except Exception as error:
            print(f"Ошибка проверки {pos['position_id']}: {error}")
            continue
        if result is None:
            continue
        save_signal_result(result)
        close_signal(pos["position_id"], "closed")
        finished.append(result)
    return finished
