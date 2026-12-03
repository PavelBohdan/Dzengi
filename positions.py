# -*- coding: utf-8 -*-
"""Сохранение сигналов и честная проверка результата по закрытым свечам."""

from datetime import datetime, timezone
from typing import Dict, List, Optional

from execution import directional_returns, simulate_exit
from indicators import closed_rows, klines_to_dataframe
from storage import close_signal, complete_signal, get_open_signals, save_signal


def save_position(result: Dict, horizon: int, settings: Optional[Dict] = None) -> Dict:
    settings = settings or {}
    direction = result.get("direction", "short")
    strategy = result.get("strategy", "bearish_score")
    score = result.get("score", result.get("bearish_score"))
    position = {
        "position_id": result.get("position_id") or (
            f"{result['symbol']}_{result['interval']}_{result['candle_time']}"
            f"_{direction}_{strategy}"
        ),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "symbol": result["symbol"],
        "interval": result["interval"],
        "candle_time": result["candle_time"],
        "direction": direction,
        "strategy": strategy,
        "score": score,
        "signal": result["signal"],
        "bearish_score": result.get("bearish_score", score if direction == "short" else None),
        "entry_price": result["price"],
        "support": result["support"],
        "resistance": result["resistance"],
        "target_1": result["target_1"],
        "target_2": result["target_2"],
        "invalidation_level": result["invalidation_level"],
        "reasons": result["reasons"],
        "evaluation_horizon_bars": horizon,
        "commission_pct_per_side": settings.get("commission_pct_per_side"),
        "slippage_pct": settings.get("slippage_pct"),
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

    entry = float(df.iloc[0]["open"])
    target_1 = float(pos["target_1"])
    target_2_value = pos.get("target_2")
    target_2 = float(target_2_value if target_2_value is not None else target_1)
    invalidation = float(pos["invalidation_level"])
    direction = pos.get("direction") or "short"
    candles = df[["open", "high", "low", "close"]].to_dict("records")
    outcome, exit_price, bars_to_event, note = simulate_exit(
        candles, target_1, invalidation, direction
    )
    if outcome == "timeout" and len(df) < horizon:
        return None

    event_idx = bars_to_event - 1 if bars_to_event is not None else None
    sub = df.iloc[: event_idx + 1] if event_idx is not None else df
    low, high = float(sub["low"].min()), float(sub["high"].max())
    final_price = float(sub["close"].iloc[-1])
    commission = pos.get("commission_pct_per_side")
    slippage = pos.get("slippage_pct")
    gross_return, net_return = directional_returns(
        entry, exit_price, commission, slippage, direction
    )
    hit_target_2 = (
        high >= target_2 if direction == "long" else low <= target_2
    )

    return {
        "position_id": pos["position_id"],
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "symbol": pos["symbol"],
        "interval": pos["interval"],
        "direction": direction,
        "strategy": pos.get("strategy") or "bearish_score",
        "analysis_correct": outcome,
        "entry_price": entry,
        "lowest_price": low,
        "highest_price": high,
        "final_price": final_price,
        "price_change_pct": (final_price / entry - 1) * 100,
        "bars_checked": len(sub),
        "bars_to_event": bars_to_event,
        "max_drop_pct": (entry - low) / entry * 100,
        "max_rise_pct": (high - entry) / entry * 100,
        "hit_target_2": int(outcome == "yes" and hit_target_2),
        "result_note": note,
        "exit_price": exit_price,
        "gross_return_pct": gross_return,
        "net_return_pct": net_return,
        "commission_pct_per_side": commission,
        "slippage_pct": slippage,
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
        complete_signal(result)
        finished.append(result)
    return finished
