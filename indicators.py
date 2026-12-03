# -*- coding: utf-8 -*-
"""
Индикаторы и расчёт риска понижения (v2).

Что изменилось по сравнению с v1:
- score = взвешенная сумма непрерывных факторов 0..1, а не сумма флагов;
- тренд (EMA) — один фактор, а не три дублирующих;
- RSI используется только как подтверждение (не «перепроданность = шорт»);
- анализируются только ЗАКРЫТЫЕ свечи (нет look-ahead);
- стакан: несколько глубин + сглаживание по нескольким замерам + фильтр спреда;
- рыночный контекст BTC/ETH как отдельный фактор;
- цели и отмена сценария считаются симметрично от ATR.
"""

import time
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import unquote

import numpy as np
import pandas as pd

KLINE_COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume", "close_time",
    "quote_volume", "trades", "taker_buy_base", "taker_buy_quote", "ignore",
]

INTERVAL_MINUTES = {
    "1m": 1, "5m": 5, "15m": 15, "30m": 30,
    "1h": 60, "4h": 240, "1d": 1440, "1w": 10080,
}

CORE_WEIGHTS = {
    "trend": 0.22,
    "momentum": 0.16,
    "volume": 0.16,
    "structure": 0.14,
    "orderbook": 0.12,
    "volatility": 0.10,
}
CONTEXT_WEIGHT = 0.10


def interval_ms(interval: str) -> int:
    return INTERVAL_MINUTES.get(interval, 60) * 60_000


def closed_rows(rows: List[list], interval: str, now_ms: Optional[int] = None) -> List[list]:
    """Оставляет только закрытые свечи (последняя формирующаяся отбрасывается)."""
    now_ms = now_ms or int(time.time() * 1000)
    step = interval_ms(interval)
    return [r for r in rows or [] if int(r[0]) + step <= now_ms]


def klines_to_dataframe(rows: List[list]) -> pd.DataFrame:
    if not rows:
        raise ValueError("Нет закрытых свечей")
    width = min(len(rows[0]), len(KLINE_COLUMNS))
    df = pd.DataFrame([r[:width] for r in rows], columns=KLINE_COLUMNS[:width])
    df["open_time"] = pd.to_numeric(df["open_time"], errors="coerce").astype("int64")
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if "quote_volume" not in df.columns:
        df["quote_volume"] = df["volume"]
    df["date"] = pd.to_datetime(df["open_time"], unit="ms", utc=True, errors="coerce")
    return df.sort_values("open_time").reset_index(drop=True)


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    result = 100 - (100 / (1 + rs))
    result = result.mask((loss == 0) & (gain > 0), 100.0)
    return result.mask((loss == 0) & (gain == 0), 50.0)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def book_metrics(order_book: Dict[str, Any]):
    """Возвращает (средний дисбаланс по глубинам 5/10/20, спред в %)."""
    try:
        bids = sorted(((float(x[0]), float(x[1])) for x in order_book.get("bids") or []), reverse=True)
        asks = sorted((float(x[0]), float(x[1])) for x in order_book.get("asks") or [])
    except (TypeError, ValueError, IndexError):
        return 0.0, None
    if not bids or not asks:
        return 0.0, None

    mid = (bids[0][0] + asks[0][0]) / 2
    spread_pct = (asks[0][0] - bids[0][0]) / mid * 100 if mid else None

    values = []
    for depth in (5, 10, 20):
        b = sum(q for _, q in bids[:depth])
        a = sum(q for _, q in asks[:depth])
        if a + b > 0:
            values.append((b - a) / (b + a))
    return (float(np.mean(values)) if values else 0.0), spread_pct


def trend_factor(price: float, e20: float, e50: float, e200: float) -> float:
    if not np.isnan(e200) and price < e20 < e50 < e200:
        return 1.0
    if price < e20 < e50:
        return 0.85
    if price < e50:
        return 0.7
    if price < e20:
        return 0.4
    return 0.0


def analyze_symbol(
    df: pd.DataFrame,
    order_book: Dict[str, Any],
    ticker: Dict[str, Any],
    settings: Dict[str, Any],
    recent_imbalances: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """df должен содержать только ЗАКРЫТЫЕ свечи."""
    if len(df) < settings.get("min_history_bars", 60):
        raise ValueError("Недостаточно истории для анализа")

    close, volume = df["close"], df["volume"]
    last = df.iloc[-1]

    price = float(last["close"])
    ema20 = float(ema(close, 20).iloc[-1])
    ema50 = float(ema(close, 50).iloc[-1])
    ema200 = float(ema(close, 200).iloc[-1]) if len(df) >= 200 else float("nan")

    rsi_value = float(rsi(close).iloc[-1])
    if np.isnan(rsi_value):
        rsi_value = 50.0

    atr_series = atr(df)
    atr_value = float(atr_series.iloc[-1])
    if np.isnan(atr_value) or atr_value <= 0:
        atr_value = price * 0.02
    atr_median = float(atr_series.tail(50).median())
    atr_ratio = atr_value / atr_median if atr_median and not np.isnan(atr_median) else 1.0

    lookback = settings.get("support_resistance_lookback", 120)
    prev = df.iloc[:-1].tail(lookback)
    support = float(prev["low"].min())
    resistance = float(prev["high"].max())

    vol_median = float(volume.iloc[-21:-1].median())
    volume_ratio = float(last["volume"]) / vol_median if vol_median > 0 else 0.0

    bearish_candle = bool(last["close"] < last["open"])
    rng = float(last["high"] - last["low"])
    lowness = float((last["high"] - last["close"]) / rng) if rng > 0 else 0.5

    imb_now, spread_pct = book_metrics(order_book)
    imb_list = [float(x) for x in (recent_imbalances or []) if x is not None] + [imb_now]
    imbalance = float(np.mean(imb_list))

    change_24h = float(ticker.get("priceChangePercent", 0) or 0)

    reasons = []

    f_trend = trend_factor(price, ema20, ema50, ema200)
    if f_trend > 0:
        reasons.append(f"Нисходящий тренд по EMA ({f_trend:.2f})")

    f_momentum = 0.0
    if bearish_candle and rsi_value < 50:
        f_momentum = min(1.0, (50 - rsi_value) / 25)
        if rsi_value < 25:
            f_momentum *= 0.5
            reasons.append(f"RSI {rsi_value:.1f}: возможен отскок, вес снижен")
        else:
            reasons.append(f"Медвежий импульс, RSI {rsi_value:.1f}")

    f_volume = 0.0
    if bearish_candle and volume_ratio > 1.5:
        f_volume = min(1.0, (volume_ratio - 1.5) / 1.5) * (0.5 + 0.5 * lowness)
        reasons.append(f"Объём x{volume_ratio:.2f} на красной свече")

    f_structure = 0.0
    if price < support:
        f_structure = 1.0
        reasons.append(f"Пробой поддержки {support:.6g}")
    elif price <= support * 1.01:
        f_structure = 0.6
        reasons.append(f"Цена у поддержки {support:.6g}")
    elif float(last["high"]) >= resistance * 0.99 and bearish_candle:
        f_structure = 0.8
        reasons.append(f"Отбой от сопротивления {resistance:.6g}")

    f_orderbook = 0.0
    max_spread = settings.get("max_spread_pct", 0.3)
    if spread_pct is not None and spread_pct > max_spread:
        reasons.append(f"Спред {spread_pct:.2f}% слишком широк: стакан не учтён")
    elif imbalance < -0.2:
        f_orderbook = min(1.0, abs(imbalance) / 0.6)
        reasons.append(f"Стакан смещён в продажи ({imbalance:.2f})")

    f_volatility = 0.0
    if atr_ratio > 1.3 and price < ema20:
        f_volatility = min(1.0, atr_ratio - 1.0)
        reasons.append(f"Волатильность растёт (ATR x{atr_ratio:.2f})")

    factors = {
        "trend": f_trend, "momentum": f_momentum, "volume": f_volume,
        "structure": f_structure, "orderbook": f_orderbook, "volatility": f_volatility,
    }
    core_score = sum(CORE_WEIGHTS[k] * v for k, v in factors.items()) / sum(CORE_WEIGHTS.values()) * 100

    t1 = settings.get("target_atr_mult", 1.5)
    t2 = settings.get("target2_atr_mult", 3.0)
    inv = settings.get("invalidation_atr_mult", 1.5)

    return {
        "candle_time": int(last["open_time"]),
        "price": price,
        "core_score": float(core_score),
        "bearish_score": float(core_score),
        "confirmed": int(bearish_candle and price < ema20),
        "support": support,
        "resistance": resistance,
        "target_1": max(0.0, price - atr_value * t1),
        "target_2": max(0.0, price - atr_value * t2),
        "invalidation_level": price + atr_value * inv,
        "rsi": rsi_value,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "atr": atr_value,
        "atr_ratio": atr_ratio,
        "volume": float(last["volume"]),
        "volume_ratio": volume_ratio,
        "book_imbalance": imbalance,
        "spread_pct": spread_pct,
        "change_24h": change_24h,
        "f_trend": f_trend,
        "f_momentum": f_momentum,
        "f_volume": f_volume,
        "f_structure": f_structure,
        "f_orderbook": f_orderbook,
        "f_volatility": f_volatility,
        "f_context": None,
        "reasons_list": reasons,
        "reasons": "; ".join(reasons) if reasons else "Нет значимых сигналов",
    }


def market_context(results: List[Dict[str, Any]], settings: Dict[str, Any]) -> Optional[float]:
    """Доля референсных активов (BTC/ETH) с сильным базовым score. None, если их нет."""
    refs = [r for r in results if unquote(r["symbol"]).upper().startswith(("BTC", "ETH"))]
    if not refs:
        return None
    threshold = settings.get("context_core_threshold", 60)
    hot = sum(1 for r in refs if r["core_score"] >= threshold)
    return hot / len(refs)


def finalize_score(result: Dict[str, Any], context: Optional[float]) -> Dict[str, Any]:
    """Добавляет рыночный контекст и считает итоговый score 0..100."""
    result["f_context"] = context
    if context is None:
        result["bearish_score"] = result["core_score"]
    else:
        result["bearish_score"] = result["core_score"] * (1 - CONTEXT_WEIGHT) + context * CONTEXT_WEIGHT * 100
        if context > 0:
            result["reasons_list"].append(f"Слабость подтверждена рынком BTC/ETH ({context:.0%})")
            result["reasons"] = "; ".join(result["reasons_list"])
    return result
