# -*- coding: utf-8 -*-
"""SQLite-хранилище с автоматической миграцией схемы."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd

DB_PATH = Path(os.getenv("DB_PATH") or Path(__file__).resolve().parent / "monitor.db")

TABLE_COLUMNS = {
    "analysis_snapshots": [
        ("created_at", "TEXT"), ("symbol", "TEXT"), ("interval", "TEXT"),
        ("candle_time", "INTEGER"), ("price", "REAL"),
        ("bearish_score", "REAL"), ("core_score", "REAL"), ("signal", "TEXT"),
        ("confirmed", "INTEGER"),
        ("support", "REAL"), ("resistance", "REAL"),
        ("target_1", "REAL"), ("target_2", "REAL"), ("invalidation_level", "REAL"),
        ("rsi", "REAL"), ("ema20", "REAL"), ("ema50", "REAL"), ("ema200", "REAL"),
        ("atr", "REAL"), ("atr_ratio", "REAL"),
        ("volume", "REAL"), ("volume_ratio", "REAL"),
        ("book_imbalance", "REAL"), ("spread_pct", "REAL"), ("change_24h", "REAL"),
        ("f_trend", "REAL"), ("f_momentum", "REAL"), ("f_volume", "REAL"),
        ("f_structure", "REAL"), ("f_orderbook", "REAL"), ("f_volatility", "REAL"),
        ("f_context", "REAL"),
        ("reasons", "TEXT"),
    ],
    "signals": [
        ("position_id", "TEXT"), ("created_at", "TEXT"), ("symbol", "TEXT"),
        ("interval", "TEXT"), ("candle_time", "INTEGER"),
        ("signal", "TEXT"), ("bearish_score", "REAL"), ("entry_price", "REAL"),
        ("support", "REAL"), ("resistance", "REAL"),
        ("target_1", "REAL"), ("target_2", "REAL"), ("invalidation_level", "REAL"),
        ("reasons", "TEXT"), ("evaluation_horizon_bars", "INTEGER"),
        ("status", "TEXT"),
    ],
    "signal_results": [
        ("position_id", "TEXT"), ("checked_at", "TEXT"), ("symbol", "TEXT"),
        ("interval", "TEXT"), ("analysis_correct", "TEXT"),
        ("entry_price", "REAL"), ("lowest_price", "REAL"), ("highest_price", "REAL"),
        ("final_price", "REAL"), ("price_change_pct", "REAL"),
        ("bars_checked", "INTEGER"), ("bars_to_event", "INTEGER"),
        ("max_drop_pct", "REAL"), ("max_rise_pct", "REAL"),
        ("hit_target_2", "INTEGER"), ("result_note", "TEXT"),
    ],
    "klines": [
        ("symbol", "TEXT"), ("interval", "TEXT"), ("open_time", "INTEGER"),
        ("open", "REAL"), ("high", "REAL"), ("low", "REAL"), ("close", "REAL"),
        ("volume", "REAL"), ("quote_volume", "REAL"),
    ],
}

EXTRA_CONSTRAINTS = {
    "signals": ["UNIQUE(position_id)"],
    "klines": ["UNIQUE(symbol, interval, open_time)"],
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_snap_symbol_date ON analysis_snapshots(symbol, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_signals_symbol_status ON signals(symbol, status)",
    "CREATE INDEX IF NOT EXISTS idx_klines_lookup ON klines(symbol, interval, open_time)",
]

SNAPSHOT_FIELDS = [n for n, _ in TABLE_COLUMNS["analysis_snapshots"]]
SIGNAL_FIELDS = [n for n, _ in TABLE_COLUMNS["signals"]]
RESULT_FIELDS = [n for n, _ in TABLE_COLUMNS["signal_results"]]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(connect()) as conn, conn:
        for table, cols in TABLE_COLUMNS.items():
            defs = ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
            defs += [f"{name} {typ}" for name, typ in cols]
            defs += EXTRA_CONSTRAINTS.get(table, [])
            conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(defs)})")

        # Миграция старой базы: добавляем недостающие колонки
        for table, cols in TABLE_COLUMNS.items():
            existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for name, typ in cols:
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")

        for sql in INDEXES:
            conn.execute(sql)


def _insert(table: str, fields: List[str], row: Dict, ignore: bool = False) -> None:
    cols = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    verb = "INSERT OR IGNORE" if ignore else "INSERT"
    values = [row.get(f) for f in fields]
    with closing(connect()) as conn, conn:
        conn.execute(f"{verb} INTO {table} ({cols}) VALUES ({marks})", values)


def save_snapshot(result: Dict) -> None:
    row = dict(result)
    row["created_at"] = result["date"]
    _insert("analysis_snapshots", SNAPSHOT_FIELDS, row)


def save_signal(position: Dict) -> None:
    _insert("signals", SIGNAL_FIELDS, position, ignore=True)


def has_open_signal(symbol: str) -> bool:
    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT 1 FROM signals WHERE symbol = ? AND status = 'open' LIMIT 1", (symbol,)
        ).fetchone()
    return row is not None


def get_open_signals() -> List[Dict]:
    with closing(connect()) as conn:
        rows = conn.execute("SELECT * FROM signals WHERE status = 'open'").fetchall()
    return [dict(r) for r in rows]


def save_signal_result(result: Dict) -> None:
    _insert("signal_results", RESULT_FIELDS, result)


def close_signal(position_id: str, status: str = "closed") -> None:
    with closing(connect()) as conn, conn:
        conn.execute("UPDATE signals SET status = ? WHERE position_id = ?", (status, position_id))


def save_klines(symbol: str, interval: str, klines: List[list]) -> None:
    """Сохраняет ТОЛЬКО закрытые свечи (передавай результат closed_rows)."""
    rows = []
    for c in klines or []:
        if len(c) < 6:
            continue
        rows.append((
            symbol, interval, int(c[0]),
            float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5]),
            float(c[7]) if len(c) > 7 and c[7] is not None else None,
        ))
    if not rows:
        return
    with closing(connect()) as conn, conn:
        conn.executemany(
            "INSERT OR IGNORE INTO klines "
            "(symbol, interval, open_time, open, high, low, close, volume, quote_volume) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )


def recent_book_imbalances(symbol: str, n: int = 2) -> List[float]:
    if n <= 0:
        return []
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT book_imbalance FROM analysis_snapshots "
            "WHERE symbol = ? AND book_imbalance IS NOT NULL "
            "ORDER BY created_at DESC LIMIT ?",
            (symbol, n),
        ).fetchall()
    return [float(r["book_imbalance"]) for r in rows]


def performance_report() -> Dict:
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT analysis_correct, COUNT(*) AS n FROM signal_results GROUP BY analysis_correct"
        ).fetchall()
    c = {r["analysis_correct"]: r["n"] for r in rows}
    yes, no = c.get("yes", 0), c.get("no", 0)
    timeout, ambiguous = c.get("timeout", 0), c.get("ambiguous", 0)
    decided = yes + no + timeout
    return {
        "yes": yes, "no": no, "timeout": timeout, "ambiguous": ambiguous,
        "decided": decided,
        "win_rate": round(yes / decided * 100, 2) if decided else 0.0,
    }


def performance_by_group() -> pd.DataFrame:
    with closing(connect()) as conn:
        return pd.read_sql_query(
            "SELECT symbol, interval, "
            "SUM(analysis_correct='yes') AS yes, SUM(analysis_correct='no') AS no, "
            "SUM(analysis_correct='timeout') AS timeout, "
            "SUM(analysis_correct='ambiguous') AS ambiguous, "
            "AVG(price_change_pct) AS avg_change_pct "
            "FROM signal_results GROUP BY symbol, interval",
            conn,
        )


def baseline_rates() -> pd.DataFrame:
    """
    Базовая доля «успехов» при случайном входе с теми же целью/отменой/горизонтом.
    Если win_rate сигналов не выше baseline — у алгоритма нет преимущества.
    """
    with closing(connect()) as conn:
        sig = pd.read_sql_query(
            "SELECT symbol, interval, entry_price, target_1, invalidation_level, "
            "evaluation_horizon_bars FROM signals WHERE target_1 IS NOT NULL "
            "AND invalidation_level IS NOT NULL",
            conn,
        )
        out = []
        for (symbol, interval), g in sig.groupby(["symbol", "interval"]):
            k = pd.read_sql_query(
                "SELECT high, low, close FROM klines WHERE symbol = ? AND interval = ? "
                "ORDER BY open_time",
                conn, params=(symbol, interval),
            )
            horizon = int(g["evaluation_horizon_bars"].dropna().iloc[0] or 12)
            t_pct = float(((g["entry_price"] - g["target_1"]) / g["entry_price"]).mean())
            i_pct = float(((g["invalidation_level"] - g["entry_price"]) / g["entry_price"]).mean())
            if len(k) <= horizon + 1 or t_pct <= 0 or i_pct <= 0:
                continue

            highs, lows, closes = k["high"].values, k["low"].values, k["close"].values
            yes = no = timeout = 0
            for i in range(len(k) - horizon):
                target = closes[i] * (1 - t_pct)
                stop = closes[i] * (1 + i_pct)
                result = "timeout"
                for j in range(i + 1, i + 1 + horizon):
                    hit_t, hit_s = lows[j] <= target, highs[j] >= stop
                    if hit_t and hit_s:
                        result = "ambiguous"
                        break
                    if hit_t:
                        result = "yes"
                        break
                    if hit_s:
                        result = "no"
                        break
                if result == "yes":
                    yes += 1
                elif result == "no":
                    no += 1
                elif result == "timeout":
                    timeout += 1
            decided = yes + no + timeout
            if decided:
                out.append({
                    "symbol": symbol, "interval": interval, "samples": decided,
                    "baseline_win_rate": round(yes / decided * 100, 2),
                })
    return pd.DataFrame(out, columns=["symbol", "interval", "samples", "baseline_win_rate"])
