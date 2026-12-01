# -*- coding: utf-8 -*-
"""SQLite-хранилище: снимки анализа, сигналы, результаты, свечи."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

DB_PATH = Path(os.getenv("DB_PATH") or Path(__file__).resolve().parent / "monitor.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS analysis_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    price REAL, bearish_score REAL, signal TEXT,
    support REAL, resistance REAL,
    expected_down_level REAL, expected_up_level REAL,
    stop_loss_level REAL, take_profit_level REAL,
    rsi REAL, ema20 REAL, ema50 REAL, ema200 REAL, atr REAL,
    volume REAL, volume_spike REAL, book_imbalance REAL, change_24h REAL,
    reasons TEXT
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    signal TEXT, bearish_score REAL, entry_price REAL,
    support REAL, resistance REAL,
    expected_down_level REAL, expected_up_level REAL,
    stop_loss_level REAL, take_profit_level REAL,
    reasons TEXT,
    evaluation_horizon_bars INTEGER,
    status TEXT DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS signal_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    analysis_correct TEXT,
    entry_price REAL, lowest_price REAL, highest_price REAL, final_price REAL,
    price_change_pct REAL,
    bars_checked INTEGER,
    result_note TEXT
);

CREATE TABLE IF NOT EXISTS klines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    open_time INTEGER NOT NULL,
    open REAL, high REAL, low REAL, close REAL,
    volume REAL, quote_volume REAL,
    UNIQUE(symbol, interval, open_time)
);

CREATE INDEX IF NOT EXISTS idx_snap_symbol_date ON analysis_snapshots(symbol, created_at);
CREATE INDEX IF NOT EXISTS idx_signals_symbol_status ON signals(symbol, status);
CREATE INDEX IF NOT EXISTS idx_klines_lookup ON klines(symbol, interval, open_time);
"""

SNAPSHOT_FIELDS = [
    "created_at", "symbol", "interval", "price", "bearish_score", "signal",
    "support", "resistance", "expected_down_level", "expected_up_level",
    "stop_loss_level", "take_profit_level", "rsi", "ema20", "ema50", "ema200",
    "atr", "volume", "volume_spike", "book_imbalance", "change_24h", "reasons",
]

SIGNAL_FIELDS = [
    "position_id", "created_at", "symbol", "interval", "signal", "bearish_score",
    "entry_price", "support", "resistance", "expected_down_level",
    "expected_up_level", "stop_loss_level", "take_profit_level", "reasons",
    "evaluation_horizon_bars", "status",
]

RESULT_FIELDS = [
    "position_id", "checked_at", "symbol", "interval", "analysis_correct",
    "entry_price", "lowest_price", "highest_price", "final_price",
    "price_change_pct", "bars_checked", "result_note",
]


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(connect()) as conn, conn:
        conn.executescript(SCHEMA)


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


def load_snapshots(symbol: str, limit: int = 500) -> pd.DataFrame:
    with closing(connect()) as conn:
        return pd.read_sql_query(
            "SELECT created_at, price, bearish_score FROM analysis_snapshots "
            "WHERE symbol = ? ORDER BY created_at DESC LIMIT ?",
            conn, params=(symbol, limit),
        ).sort_values("created_at")


def performance_report() -> Dict:
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT analysis_correct, COUNT(*) AS n FROM signal_results GROUP BY analysis_correct"
        ).fetchall()
    counts = {r["analysis_correct"]: r["n"] for r in rows}
    correct = counts.get("yes", 0)
    incorrect = counts.get("no", 0)
    total = correct + incorrect
    return {
        "correct": correct,
        "incorrect": incorrect,
        "accuracy": round(correct / total * 100, 2) if total else 0.0,
    }
