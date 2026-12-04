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


class InsufficientHistoryError(ValueError):
    def __init__(self, available: int, required: int):
        self.available = available
        self.required = required
        super().__init__(
            f"Недостаточно истории для анализа: доступно {available} закрытых свечей, "
            f"требуется минимум {required}"
        )


CORE_WEIGHTS = {
    "trend": 0.22,
    "momentum": 0.16,
    "volume": 0.16,
    "structure": 0.14,
    "orderbook": 0.12,
    "volatility": 0.10,
}
CONTEXT_WEIGHT = 0.10
BULLISH_WEIGHTS = {
    "trend": 0.22,
    "momentum": 0.16,
    "volume": 0.16,
    "structure": 0.14,
    "orderbook": 0.12,
    "volatility": 0.10,
}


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
    minimum_history = int(settings.get("min_history_bars", 60))
    if len(df) < minimum_history:
        raise InsufficientHistoryError(len(df), minimum_history)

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


def analyze_bullish(
    df: pd.DataFrame,
    bearish: Dict[str, Any],
    settings: Dict[str, Any],
) -> Dict[str, Any]:
    """Calculate bullish factors from the same closed candles as the bearish analysis."""
    last = df.iloc[-1]
    price = float(last["close"])
    ema20 = float(bearish["ema20"])
    ema50 = float(bearish["ema50"])
    ema200 = float(bearish["ema200"])
    rsi_value = float(bearish["rsi"])
    bullish_candle = bool(last["close"] > last["open"])

    f_trend = 0.0
    if not np.isnan(ema200) and price > ema20 > ema50 > ema200:
        f_trend = 1.0
    elif price > ema20 > ema50:
        f_trend = 0.85
    elif price > ema50:
        f_trend = 0.7
    elif price > ema20:
        f_trend = 0.4

    f_momentum = 0.0
    if bullish_candle and 45 <= rsi_value < 75:
        f_momentum = min(1.0, (rsi_value - 40) / 25)

    f_volume = 0.0
    if bullish_candle and bearish["volume_ratio"] > 1.5:
        candle_range = float(last["high"] - last["low"])
        closeness = (
            float((last["close"] - last["low"]) / candle_range)
            if candle_range > 0 else 0.5
        )
        f_volume = min(1.0, (bearish["volume_ratio"] - 1.5) / 1.5) * (
            0.5 + 0.5 * closeness
        )

    f_structure = 0.0
    if price > bearish["resistance"]:
        f_structure = 1.0
    elif bullish_candle and float(last["low"]) <= bearish["support"] * 1.01:
        f_structure = 0.7

    f_orderbook = 0.0
    spread = bearish["spread_pct"]
    if spread is None or spread <= settings.get("max_spread_pct", 0.3):
        imbalance = float(bearish["book_imbalance"])
        if imbalance > 0.2:
            f_orderbook = min(1.0, imbalance / 0.6)

    f_volatility = 0.0
    if bearish["atr_ratio"] > 1.3 and price > ema20:
        f_volatility = min(1.0, bearish["atr_ratio"] - 1.0)

    factors = {
        "trend": f_trend,
        "momentum": f_momentum,
        "volume": f_volume,
        "structure": f_structure,
        "orderbook": f_orderbook,
        "volatility": f_volatility,
    }
    core_score = sum(
        BULLISH_WEIGHTS[key] * value for key, value in factors.items()
    ) / sum(BULLISH_WEIGHTS.values()) * 100

    reasons = []
    if f_trend > 0:
        reasons.append(f"Восходящий тренд по EMA ({f_trend:.2f})")
    if f_momentum > 0:
        reasons.append(f"Бычий импульс, RSI {rsi_value:.1f}")
    elif rsi_value >= 75:
        reasons.append(f"RSI {rsi_value:.1f}: импульс перегрет")
    if f_volume > 0:
        reasons.append(f"Объём x{bearish['volume_ratio']:.2f} на зелёной свече")
    if f_structure == 1.0:
        reasons.append(f"Пробой сопротивления {bearish['resistance']:.6g}")
    elif f_structure > 0:
        reasons.append(f"Отскок от поддержки {bearish['support']:.6g}")
    if f_orderbook > 0:
        reasons.append(f"Стакан смещён в покупки ({bearish['book_imbalance']:.2f})")
    if f_volatility > 0:
        reasons.append(f"Волатильность растёт (ATR x{bearish['atr_ratio']:.2f})")

    return {
        "bullish_core_score": float(core_score),
        "bullish_score": float(core_score),
        "bullish_confirmed": int(bullish_candle and price > ema20 and rsi_value >= 45),
        "f_bull_trend": f_trend,
        "f_bull_momentum": f_momentum,
        "f_bull_volume": f_volume,
        "f_bull_structure": f_structure,
        "f_bull_orderbook": f_orderbook,
        "f_bull_volatility": f_volatility,
        "bullish_reasons": reasons,
        "bullish_reasons_text": "; ".join(reasons) if reasons else "Нет бычьих факторов",
    }


def market_bullish_context(results: List[Dict[str, Any]], settings: Dict[str, Any]):
    refs = [r for r in results if unquote(r["symbol"]).upper().startswith(("BTC", "ETH"))]
    if not refs:
        return None
    threshold = settings.get("context_core_threshold", 60)
    hot = sum(1 for r in refs if r["bullish_core_score"] >= threshold)
    return hot / len(refs)


def finalize_bullish_score(result: Dict[str, Any], context: Optional[float]):
    result["bullish_context"] = context
    if context is not None:
        result["bullish_score"] = (
            result["bullish_core_score"] * (1 - CONTEXT_WEIGHT)
            + context * CONTEXT_WEIGHT * 100
        )
        if context > 0:
            result["bullish_reasons"].append(
                f"Рост подтверждён рынком BTC/ETH ({context:.0%})"
            )
            result["bullish_reasons_text"] = "; ".join(result["bullish_reasons"])
    return result


def higher_timeframe_is_bullish(df: Optional[pd.DataFrame]) -> bool:
    if df is None or len(df) < 50:
        return False
    close = df["close"]
    return bool(
        close.iloc[-1] > ema(close, 20).iloc[-1] > ema(close, 50).iloc[-1]
    )


def bullish_candidates(
    df: pd.DataFrame,
    higher_df: Optional[pd.DataFrame],
    result: Dict[str, Any],
    settings: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Create independent long-only candidates; execution remains disabled for these."""
    price = float(result["price"])
    atr_value = float(result["atr"])
    target_1 = price + atr_value * settings.get("target_atr_mult", 1.5)
    target_2 = price + atr_value * settings.get("target2_atr_mult", 3.0)
    invalidation = max(
        0.0, price - atr_value * settings.get("invalidation_atr_mult", 1.5)
    )
    higher_trend = higher_timeframe_is_bullish(higher_df)
    candidates = []

    def add(strategy, score, label, reasons):
        candidates.append({
            "direction": "long",
            "strategy": strategy,
            "score": float(min(100, max(0, score))),
            "bullish_score": float(result["bullish_score"]),
            "signal": label,
            "price": price,
            "support": result["support"],
            "resistance": result["resistance"],
            "target_1": target_1,
            "target_2": target_2,
            "invalidation_level": invalidation,
            "reasons": "; ".join(reasons),
            "candle_time": result["candle_time"],
        })

    score_threshold = settings.get("bullish_alert_threshold", 65)
    bullish_score_passed = (
        result["bullish_score"] >= score_threshold and result["bullish_confirmed"]
    )
    if bullish_score_passed:
        add(
            "bullish_score",
            result["bullish_score"],
            "Бычий импульс",
            result["bullish_reasons"] or ["Бычий score подтверждён закрытой свечой"],
        )

    breakout_lookback = max(2, int(settings.get("breakout_lookback", 24)))
    previous = df.iloc[:-1].tail(breakout_lookback)
    if not previous.empty:
        breakout_level = float(previous["high"].max())
        last = df.iloc[-1]
        volume_min = settings.get("breakout_volume_ratio", 1.5)
        breakout = (
            higher_trend
            and float(last["close"]) > breakout_level
            and float(last["close"]) > float(last["open"])
            and result["volume_ratio"] >= volume_min
        )
        if breakout:
            distance_pct = (price / breakout_level - 1) * 100
            score = (
                65
                + min(15, max(0, distance_pct) * 20)
                + min(20, (result["volume_ratio"] - volume_min) * 10)
            )
            if bullish_score_passed and score >= settings.get("breakout_alert_threshold", 70):
                add(
                    "breakout",
                    score,
                    "Пробой сопротивления",
                    [
                        f"Закрытие выше уровня {breakout_level:.6g}",
                        f"Объём x{result['volume_ratio']:.2f}",
                        "Восходящий тренд на старшем интервале",
                    ],
                )

    pullback_tolerance = settings.get("pullback_ema_tolerance_pct", 1.0) / 100
    last = df.iloc[-1]
    ema20 = float(result["ema20"])
    low_ratio = float(last["low"]) / ema20 if ema20 > 0 else 0
    pullback = (
        higher_trend
        and ema20 > 0
        and 1 - pullback_tolerance <= low_ratio <= 1 + pullback_tolerance
        and float(last["close"]) > ema20
        and float(last["close"]) > float(last["open"])
        and float(last["close"]) > float(df.iloc[-2]["close"])
    )
    if pullback:
        score = 70 + min(20, max(0, result["rsi"] - 45) * 0.5)
        if bullish_score_passed and score >= settings.get("pullback_alert_threshold", 70):
            add(
                "pullback",
                score,
                "Покупка на подтверждённом откате",
                [
                    f"Отскок от EMA20 {ema20:.6g}",
                    "Цена выше EMA20 на закрытии",
                    "Восходящий тренд на старшем интервале",
                ],
            )

    return candidates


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
