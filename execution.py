"""Simple OHLC execution assumptions for short-signal evaluation."""

from typing import Dict, Iterable, Optional, Tuple


def simulate_short_exit(
    candles: Iterable[Dict[str, float]], target: float, stop: float
) -> Tuple[str, Optional[float], Optional[int], str]:
    """Return outcome, raw exit price, bars to event, and explanatory note."""
    candles = list(candles)
    for index, candle in enumerate(candles):
        open_price = float(candle["open"])
        if open_price >= stop:
            return "no", open_price, index + 1, "Стоп сработал на открытии свечи"
        if open_price <= target:
            return "yes", open_price, index + 1, "Цель достигнута на открытии свечи"

        hit_target = float(candle["low"]) <= target
        hit_stop = float(candle["high"]) >= stop
        if hit_target and hit_stop:
            return (
                "ambiguous",
                None,
                index + 1,
                "Цель и отмена в одной свече: порядок неизвестен",
            )
        if hit_target:
            return "yes", target, index + 1, "Цена достигла цели до отмены сценария"
        if hit_stop:
            return "no", stop, index + 1, "Цена достигла уровня отмены до цели"

    return "timeout", float(candles[-1]["close"]), None, "Цель и отмена не достигнуты"


def simulate_long_exit(
    candles: Iterable[Dict[str, float]], target: float, stop: float
) -> Tuple[str, Optional[float], Optional[int], str]:
    """Return outcome, raw exit price, bars to event, and explanatory note."""
    candles = list(candles)
    for index, candle in enumerate(candles):
        open_price = float(candle["open"])
        if open_price <= stop:
            return "no", open_price, index + 1, "Стоп сработал на открытии свечи"
        if open_price >= target:
            return "yes", open_price, index + 1, "Цель достигнута на открытии свечи"

        hit_target = float(candle["high"]) >= target
        hit_stop = float(candle["low"]) <= stop
        if hit_target and hit_stop:
            return (
                "ambiguous",
                None,
                index + 1,
                "Цель и отмена в одной свече: порядок неизвестен",
            )
        if hit_target:
            return "yes", target, index + 1, "Цена достигла цели до отмены сценария"
        if hit_stop:
            return "no", stop, index + 1, "Цена достигла уровня отмены до цели"

    return "timeout", float(candles[-1]["close"]), None, "Цель и отмена не достигнуты"


def simulate_exit(
    candles: Iterable[Dict[str, float]],
    target: float,
    stop: float,
    direction: str,
) -> Tuple[str, Optional[float], Optional[int], str]:
    if direction == "long":
        return simulate_long_exit(candles, target, stop)
    if direction == "short":
        return simulate_short_exit(candles, target, stop)
    raise ValueError(f"Unsupported trade direction: {direction}")


def short_returns(
    entry_price: float,
    exit_price: Optional[float],
    commission_pct_per_side: Optional[float],
    slippage_pct: Optional[float],
) -> Tuple[Optional[float], Optional[float]]:
    """Return gross and net short returns, or None when an exit/cost is unknown."""
    if exit_price is None or entry_price <= 0:
        return None, None

    gross = (entry_price - exit_price) / entry_price * 100
    if commission_pct_per_side is None or slippage_pct is None:
        return gross, None

    entry_fill = entry_price * (1 - slippage_pct / 100)
    exit_fill = exit_price * (1 + slippage_pct / 100)
    if entry_fill <= 0:
        return gross, None
    net = (
        (entry_fill - exit_fill) / entry_fill * 100
        - commission_pct_per_side * (1 + exit_fill / entry_fill)
    )
    return gross, net


def long_returns(
    entry_price: float,
    exit_price: Optional[float],
    commission_pct_per_side: Optional[float],
    slippage_pct: Optional[float],
) -> Tuple[Optional[float], Optional[float]]:
    """Return gross and net long returns, or None when an exit/cost is unknown."""
    if exit_price is None or entry_price <= 0:
        return None, None

    gross = (exit_price - entry_price) / entry_price * 100
    if commission_pct_per_side is None or slippage_pct is None:
        return gross, None

    entry_fill = entry_price * (1 + slippage_pct / 100)
    exit_fill = exit_price * (1 - slippage_pct / 100)
    if entry_fill <= 0:
        return gross, None
    net = (
        (exit_fill - entry_fill) / entry_fill * 100
        - commission_pct_per_side * (1 + exit_fill / entry_fill)
    )
    return gross, net


def directional_returns(
    entry_price: float,
    exit_price: Optional[float],
    commission_pct_per_side: Optional[float],
    slippage_pct: Optional[float],
    direction: str,
) -> Tuple[Optional[float], Optional[float]]:
    if direction == "long":
        return long_returns(entry_price, exit_price, commission_pct_per_side, slippage_pct)
    if direction == "short":
        return short_returns(entry_price, exit_price, commission_pct_per_side, slippage_pct)
    raise ValueError(f"Unsupported trade direction: {direction}")
