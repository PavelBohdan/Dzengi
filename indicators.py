# -*- coding: utf-8 -*-
"""Индикаторы и расчёт риска понижения."""

from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

KLINE_COLUMNS = [
    "open_time", "open", "high", "low", "close", "volume", "close_time",
    "quote_volume", "trades", "taker_buy_base", "taker_buy_quote", "ignore",
]


def klines_to_dataframe(rows: List[list]) -> pd.DataFrame:
    if not rows:
        raise ValueError("Пустой ответ klines")
    width = min(len(rows[0]), len(KLINE_COLUMNS))
    df = pd.DataFrame([r[:width] for r in rows], columns=KLINE_COLUMNS[:width])
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if "quote_volume" not in df.columns:
        df["quote_volume"] = df["volume"]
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
    return float(window["low"].min()), float(window["high"].max())


def analyze_symbol(df: pd.DataFrame, order_book: Dict[str, Any], ticker: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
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

    support, resistance = support_resistance(df, settings.get("support_resistance_lookback", 120))

    avg_volume = float(volume.rolling(20).mean().iloc[-1])
    last_volume = float(volume.iloc[-1])
    volume_spike = last_volume / avg_volume if avg_volume else 0.0

    change_24h = float(ticker.get("priceChangePercent", 0) or 0)

    bids = order_book.get("bids") or []
    asks = order_book.get("asks") or []
    bid_volume = sum(float(x[1]) for x in bids[:20])
    ask_volume = sum(float(x[1]) for x in asks[:20])
    total = bid_volume + ask_volume
    book_imbalance = (bid_volume - ask_volume) / total if total else 0.0

    score = 0.0
    reasons = []

    if price < ema20:
        score += 15
        reasons.append("Цена ниже EMA20")
    if price < ema50:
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

    dist = atr_value if not np.isnan(atr_value) else price * 0.02

    return {
        "price": price,
        "bearish_score": min(100.0, score),
        "support": support,
        "resistance": resistance,
        # Медвежий сценарий: цель 1 — вниз на 1 ATR, цель 2 — вниз на 2.5 ATR,
        # отмена сценария (stop) — вверх на 1.5 ATR.
        "expected_down_level": max(0.0, price - dist),
        "expected_up_level": price + dist,
        "stop_loss_level": price + dist * 1.5,
        "take_profit_level": max(0.0, price - dist * 2.5),
        "rsi": rsi_value,
        "ema20": ema20,
        "ema50": ema50,
        "ema200": ema200,
        "atr": atr_value,
        "volume": last_volume,
        "volume_spike": volume_spike,
        "book_imbalance": book_imbalance,
        "change_24h": change_24h,
        "reasons": "; ".join(reasons) if reasons else "Нет значимых сигналов",
    }
