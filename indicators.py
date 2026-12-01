# -*- coding: utf-8 -*-
"""
Технические индикаторы и расчёт вероятного риска понижения.
"""

from typing import Dict, List, Tuple

import numpy as np
import pandas as pd


def klines_to_dataframe(rows: List[list]) -> pd.DataFrame:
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

    numeric = ["open", "high", "low", "close", "volume", "quote_volume"]
    for col in numeric:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    df["date"] = pd.to_datetime(df["open_time"], unit="ms", utc=True, errors="coerce")
    return df.sort_values("date").reset_index(drop=True)


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def support_resistance(df: pd.DataFrame, lookback: int = 120) -> Tuple[float, float]:
    window = df.tail(lookback)
    support = float(window["low"].min())
    resistance = float(window["high"].max())
    return support, resistance


def analyze_symbol(
    df: pd.DataFrame,
    order_book: Dict[str, Any],
    ticker: Dict[str, Any],
    settings: Dict[str, Any],
) -> Dict[str, float]:
    if len(df) < settings.get("min_history_bars", 60):
        raise ValueError("Недостаточно истории для анализа")

    close = df["close"]
    volume = df["volume"]

    price = float(close.iloc[-1])
    ema20 = float(ema(close, 20).iloc[-1])
    ema50 = float(ema(close, 50).iloc[-1])
    ema200 = float(ema(close, 200).iloc[-1]) if len(df) >= 200 else float("nan")
    rsi_value = float(rsi(close).iloc[-1])
    atr_value = float(atr(df).iloc[-1])

    support, resistance = support_resistance(
        df,
        settings.get("support_resistance_lookback", 120),
    )

    avg_volume = float(volume.rolling(20).mean().iloc[-1])
    last_volume = float(volume.iloc[-1])
    volume_spike = last_volume / avg_volume if avg_volume else 0.0

    change_24h = float(ticker.get("priceChangePercent", 0) or 0)

    bids = order_book.get("bids") or []
    asks = order_book.get("asks") or []

    bid_volume = sum(float(x[1]) for x in bids[:20]) if bids else 0.0
    ask_volume = sum(float(x[1]) for x in asks[:20]) if asks else 0.0
    book_imbalance = (bid_volume - ask_volume) / (bid_volume + ask_volume) if bid_volume + ask_volume else 0.0

    score = 0.0
    reasons = []

    if not np.isnan(ema20) and price < ema20:
        score += 15
        reasons.append("Цена ниже EMA20")

    if not np.isnan(ema50) and price < ema50:
        score += 15
        reasons.append("Цена ниже EMA50")

    if not np.isnan(ema200) and price < ema200:
        score += 15
        reasons.append("Цена ниже EMA200")

    if rsi_value < settings.get("rsi_oversold", 35):
        score += 10
        reasons.append(f"RSI перепродан: {rsi_value:.1f}")

    if rsi_value > settings.get("rsi_overbought", 70):
        score += 10
        reasons.append(f"RSI перекуплен: {rsi_value:.1f}")

    if volume_spike >= settings.get("volume_spike_multiplier", 1.8) and change_24h < 0:
        score += 15
        reasons.append(f"Объёмный всплеск на падении: x{volume_spike:.2f}")

    if book_imbalance < -0.25:
        score += 10
        reasons.append(f"Стакан смещён в продажи: {book_imbalance:.2f}")

    if price <= support * 1.01:
        score += 10
        reasons.append(f"Цена у поддержки: {support:.2f}")

    if price >= resistance * 0.99:
        score += 10
        reasons.append(f"Цена у сопротивления: {resistance:.2f}")

    if change_24h < -3:
        score += 10
        reasons.append(f"Сильное снижение за 24ч: {change_24h:.2f}%")

    score = min(100.0, score)

    # Границы вероятного движения на основе ATR
    atr_distance = atr_value if not np.isnan(atr_value) else price * 0.02

    return {
        "price": price,
        "bearish_score": score,
        "support": support,
        "resistance": resistance,
        "expected_down_level": max(0.0, price - atr_distance),
        "expected_up_level": price + atr_distance,
        "stop_loss_level": max(0.0, price - atr_distance * 1.5),
        "take_profit_level": max(0.0, price - atr_distance * 2.5),
        "rsi": rsi_value,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "atr": atr_value,
        "volume_spike": volume_spike,
        "book_imbalance": book_imbalance,
        "change_24h": change_24h,
        "reasons": "; ".join(reasons) if reasons else "Нет значимых сигналов",
    }
