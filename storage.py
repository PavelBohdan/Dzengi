# -*- coding: utf-8 -*-
"""SQLite-хранилище с автоматической миграцией схемы."""

import os
import random
import sqlite3
import math
from contextlib import closing
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd

from execution import short_returns, simulate_short_exit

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
        ("status", "TEXT"), ("commission_pct_per_side", "REAL"), ("slippage_pct", "REAL"),
    ],
    "signal_results": [
        ("position_id", "TEXT"), ("checked_at", "TEXT"), ("symbol", "TEXT"),
        ("interval", "TEXT"), ("analysis_correct", "TEXT"),
        ("entry_price", "REAL"), ("lowest_price", "REAL"), ("highest_price", "REAL"),
        ("final_price", "REAL"), ("price_change_pct", "REAL"),
        ("bars_checked", "INTEGER"), ("bars_to_event", "INTEGER"),
        ("max_drop_pct", "REAL"), ("max_rise_pct", "REAL"),
        ("hit_target_2", "INTEGER"), ("result_note", "TEXT"),
        ("exit_price", "REAL"), ("gross_return_pct", "REAL"), ("net_return_pct", "REAL"),
        ("commission_pct_per_side", "REAL"), ("slippage_pct", "REAL"),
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


def complete_signal(result: Dict) -> None:
    """Persist a result and close its signal in one transaction, exactly once."""
    fields = RESULT_FIELDS
    cols = ", ".join(fields)
    marks = ", ".join("?" * len(fields))
    values = [result.get(field) for field in fields]
    with closing(connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            f"INSERT INTO signal_results ({cols}) SELECT {marks} "
            "WHERE NOT EXISTS (SELECT 1 FROM signal_results WHERE position_id = ?)",
            values + [result["position_id"]],
        )
        conn.execute(
            "UPDATE signals SET status = 'closed' WHERE position_id = ?",
            (result["position_id"],),
        )
        conn.commit()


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
            "AVG(price_change_pct) AS avg_change_pct, "
            "AVG(net_return_pct) AS avg_net_return_pct "
            "FROM signal_results GROUP BY symbol, interval",
            conn,
        )


def score_calibration() -> pd.DataFrame:
    with closing(connect()) as conn:
        rows = pd.read_sql_query(
            "SELECT s.bearish_score, r.analysis_correct "
            "FROM signals s JOIN signal_results r USING (position_id) "
            "WHERE s.bearish_score IS NOT NULL",
            conn,
        )
    columns = ["score_band", "signals", "target_hits", "stops", "timeouts", "ambiguous", "hit_rate_pct"]
    if rows.empty:
        return pd.DataFrame(columns=columns)

    def band(score):
        if score < 50:
            return "<50"
        if score < 60:
            return "50–59"
        if score < 70:
            return "60–69"
        if score < 80:
            return "70–79"
        return "80+"

    rows["score_band"] = rows["bearish_score"].map(band)
    grouped = rows.groupby("score_band")["analysis_correct"].value_counts().unstack(fill_value=0)
    output = []
    for score_band, outcomes in grouped.iterrows():
        yes = int(outcomes.get("yes", 0))
        no = int(outcomes.get("no", 0))
        denominator = yes + no
        output.append({
            "score_band": score_band,
            "signals": int(outcomes.sum()),
            "target_hits": yes,
            "stops": no,
            "timeouts": int(outcomes.get("timeout", 0)),
            "ambiguous": int(outcomes.get("ambiguous", 0)),
            "hit_rate_pct": round(yes / denominator * 100, 1) if denominator else None,
        })
    order = {"<50": 0, "50–59": 1, "60–69": 2, "70–79": 3, "80+": 4}
    output.sort(key=lambda row: order[row["score_band"]])
    return pd.DataFrame(output, columns=columns)


def wilson_interval(successes: int, trials: int, z: float = 1.96):
    if trials <= 0:
        return None, None
    proportion = successes / trials
    denominator = 1 + z * z / trials
    center = (proportion + z * z / (2 * trials)) / denominator
    margin = (
        z * math.sqrt(
            proportion * (1 - proportion) / trials + z * z / (4 * trials * trials)
        )
        / denominator
    )
    return max(0.0, center - margin) * 100, min(1.0, center + margin) * 100


def holdout_report() -> Dict:
    """Evaluate the latest chronological 30% separately from earlier results."""
    with closing(connect()) as conn:
        rows = pd.read_sql_query(
            "SELECT s.created_at, r.analysis_correct "
            "FROM signals s JOIN signal_results r USING (position_id) "
            "ORDER BY s.created_at",
            conn,
        )
    if rows.empty:
        return {
            "training_signals": 0, "holdout_signals": 0, "resolved": 0,
            "target_hits": 0, "stops": 0, "timeouts": 0, "ambiguous": 0,
            "target_rate_pct": None, "ci_low_pct": None, "ci_high_pct": None,
        }

    split = (
        min(len(rows) - 1, max(1, math.ceil(len(rows) * 0.7)))
        if len(rows) > 1 else len(rows)
    )
    holdout = rows.iloc[split:]
    counts = holdout["analysis_correct"].value_counts()
    targets, stops = int(counts.get("yes", 0)), int(counts.get("no", 0))
    resolved = targets + stops
    low, high = wilson_interval(targets, resolved)
    return {
        "training_signals": split,
        "holdout_signals": len(holdout),
        "resolved": resolved,
        "target_hits": targets,
        "stops": stops,
        "timeouts": int(counts.get("timeout", 0)),
        "ambiguous": int(counts.get("ambiguous", 0)),
        "target_rate_pct": round(targets / resolved * 100, 1) if resolved else None,
        "ci_low_pct": round(low, 1) if low is not None else None,
        "ci_high_pct": round(high, 1) if high is not None else None,
    }


def baseline_rates() -> pd.DataFrame:
    """
    Baseline из детерминированных неперекрывающихся окон с теми же средними
    уровнями цели/отмены и горизонтом, что у сигналов данной группы.
    """
    with closing(connect()) as conn:
        sig = pd.read_sql_query(
            "SELECT symbol, interval, entry_price, target_1, invalidation_level, "
            "evaluation_horizon_bars, candle_time, commission_pct_per_side, slippage_pct "
            "FROM signals WHERE target_1 IS NOT NULL "
            "AND invalidation_level IS NOT NULL",
            conn,
        )
        out = []
        for (symbol, interval), g in sig.groupby(["symbol", "interval"]):
            k = pd.read_sql_query(
                "SELECT open_time, open, high, low, close FROM klines "
                "WHERE symbol = ? AND interval = ? "
                "ORDER BY open_time",
                conn, params=(symbol, interval),
            )
            horizons = g["evaluation_horizon_bars"].dropna()
            horizon = max(1, int(round(horizons.mean()))) if not horizons.empty else 12
            t_pct = float(((g["entry_price"] - g["target_1"]) / g["entry_price"]).mean())
            i_pct = float(((g["invalidation_level"] - g["entry_price"]) / g["entry_price"]).mean())
            if len(k) <= horizon + 1 or t_pct <= 0 or i_pct <= 0:
                continue

            fees = g["commission_pct_per_side"].dropna()
            slips = g["slippage_pct"].dropna()
            fee = float(fees.mean()) if len(fees) == len(g) else None
            slip = float(slips.mean()) if len(slips) == len(g) else None
            yes = no = timeout = ambiguous = 0
            net_returns = []
            offset = random.Random(f"{symbol}:{interval}").randrange(horizon + 1)
            signal_candles = set(g["candle_time"].dropna().astype(int))
            for i in range(offset, len(k) - horizon - 1, horizon + 1):
                window_times = k["open_time"].iloc[i:i + horizon + 1].astype(int)
                if any(candle in signal_candles for candle in window_times):
                    continue
                reference = float(k.iloc[i]["close"])
                target = reference * (1 - t_pct)
                stop = reference * (1 + i_pct)
                candles = k.iloc[i + 1:i + horizon + 1].to_dict("records")
                outcome, exit_price, _, _ = simulate_short_exit(candles, target, stop)
                _, net_return = short_returns(float(candles[0]["open"]), exit_price, fee, slip)
                if net_return is not None:
                    net_returns.append(net_return)
                if outcome == "yes":
                    yes += 1
                elif outcome == "no":
                    no += 1
                elif outcome == "timeout":
                    timeout += 1
                else:
                    ambiguous += 1
            decided = yes + no + timeout
            if decided:
                out.append({
                    "symbol": symbol, "interval": interval, "samples": decided,
                    "baseline_win_rate": round(yes / decided * 100, 2),
                    "baseline_ambiguous": ambiguous,
                    "baseline_avg_net_return_pct": (
                        round(float(np.mean(net_returns)), 3) if net_returns else None
                    ),
                })
    return pd.DataFrame(
        out,
        columns=[
            "symbol", "interval", "samples", "baseline_win_rate", "baseline_ambiguous",
            "baseline_avg_net_return_pct",
        ],
    )
