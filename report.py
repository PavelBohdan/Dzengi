# -*- coding: utf-8 -*-
"""
Генератор HTML-дашборда из SQLite.
"""

import sqlite3
from pathlib import Path
from urllib.parse import unquote

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "monitor.db"
OUTPUT_DIR = BASE_DIR / "docs"
OUTPUT_FILE = OUTPUT_DIR / "index.html"



def read_table(query: str, params: tuple = ()) -> pd.DataFrame:
    with sqlite3.connect(DB_PATH) as conn:
        return pd.read_sql_query(query, conn, params=params)


def build_report():
    OUTPUT_DIR.mkdir(exist_ok=True)

    snapshots = read_table(
        """
        SELECT created_at, symbol, interval, price, bearish_score, signal,
               support, resistance, expected_down_level, expected_up_level,
               rsi, volume_spike, book_imbalance, change_24h, reasons
        FROM analysis_snapshots
        ORDER BY created_at DESC
        """
    )

    signals = read_table(
        """
        SELECT position_id, created_at, symbol, interval, signal, bearish_score,
               entry_price, expected_down_level, expected_up_level,
               stop_loss_level, take_profit_level, status, reasons
        FROM signals
        ORDER BY created_at DESC
        """
    )

    results = read_table(
        """
        SELECT r.position_id, r.checked_at, r.symbol, r.interval,
               r.analysis_correct, r.entry_price, r.final_price,
               r.price_change_pct, r.result_note,
               s.bearish_score
        FROM signal_results r
        LEFT JOIN signals s ON s.position_id = r.position_id
        ORDER BY r.checked_at DESC
        """
    )

    if snapshots.empty:
        html = "<h1>Нет данных для отчёта</h1>"
        OUTPUT_FILE.write_text(html, encoding="utf-8")
        return

    latest = (
        snapshots.sort_values("created_at")
        .groupby("symbol", as_index=False)
        .tail(1)
    )

    figures = []

    for symbol in latest["symbol"].unique():
        data = snapshots[snapshots["symbol"] == symbol].sort_values("created_at")
        clean_symbol = unquote(symbol)

        fig = make_subplots(
            rows=2,
            cols=1,
            shared_xaxes=True,
            row_heights=[0.7, 0.3],
            vertical_spacing=0.08,
        )

        fig.add_trace(
            go.Scatter(
                x=data["created_at"],
                y=data["price"],
                name="Цена",
                line=dict(color="#1f77b4", width=2),
            ),
            row=1,
            col=1,
        )

        fig.add_trace(
            go.Scatter(
                x=data["created_at"],
                y=data["support"],
                name="Поддержка",
                line=dict(color="#2ca02c", dash="dot"),
            ),
            row=1,
            col=1,
        )

        fig.add_trace(
            go.Scatter(
                x=data["created_at"],
                y=data["resistance"],
                name="Сопротивление",
                line=dict(color="#ff7f0e", dash="dot"),
            ),
            row=1,
            col=1,
        )

        fig.add_trace(
            go.Scatter(
                x=data["created_at"],
                y=data["bearish_score"],
                name="Bearish score",
                line=dict(color="#d62728", width=2),
                fill="tozeroy",
                fillcolor="rgba(214,39,40,0.15)",
            ),
            row=2,
            col=1,
        )

        fig.update_layout(
            title=f"{clean_symbol}: цена и риск понижения",
            height=650,
            template="plotly_white",
            hovermode="x unified",
        )

        fig.update_yaxes(title_text="Цена", row=1, col=1)
        fig.update_yaxes(title_text="Score", range=[0, 100], row=2, col=1)

        figures.append(fig.to_html(full_html=False, include_plotlyjs=False))

    plotly_js = (
        "https://cdn.plot.ly/plotly-2.35.2.min.js"
    )

    cards = ""

    for _, row in latest.iterrows():
        score = row["bearish_score"]
        color = "#d62728" if score >= 65 else "#ff9800" if score >= 45 else "#2e7d32"
        cards += f"""
        <div class="card">
            <h3>{unquote(row['symbol'])}</h3>
            <p class="price">{row['price']:.6g}</p>
            <p class="score" style="color:{color}">{score:.0f}/100</p>
            <p>{row['signal']}</p>
            <p>24ч: {row['change_24h']:.2f}%</p>
            <p>RSI: {row['rsi']:.1f}</p>
        </div>
        """

    open_signals = signals[signals["status"] == "open"]
    signal_rows = ""

    for _, row in open_signals.iterrows():
        signal_rows += f"""
        <tr>
            <td>{unquote(row['symbol'])}</td>
            <td>{row['interval']}</td>
            <td>{row['bearish_score']:.0f}</td>
            <td>{row['entry_price']:.6g}</td>
            <td>{row['expected_down_level']:.6g}</td>
            <td>{row['stop_loss_level']:.6g}</td>
            <td>{row['status']}</td>
        </tr>
        """

    result_rows = ""

    for _, row in results.iterrows():
        color = (
            "#2e7d32" if row["analysis_correct"] == "yes"
            else "#d62728" if row["analysis_correct"] == "no"
            else "#9e9e9e"
        )

        result_rows += f"""
        <tr>
            <td>{unquote(row['symbol'])}</td>
            <td>{row['interval']}</td>
            <td style="color:{color}">{row['analysis_correct']}</td>
            <td>{row['entry_price']:.6g}</td>
            <td>{row['final_price']:.6g}</td>
            <td>{row['price_change_pct']:.2f}%</td>
            <td>{row['result_note']}</td>
        </tr>
        """

    html = f"""
    <!DOCTYPE html>
    <html lang="ru">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Dzengi Bearish Monitor</title>
        <script src="{plotly_js}"></script>
        <style>
            body {{
                font-family: Arial, sans-serif;
                background: #0f1115;
                color: #e6e6e6;
                margin: 0;
                padding: 24px;
            }}
            h1 {{ color: #ffffff; }}
            .grid {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
                gap: 16px;
                margin-bottom: 28px;
            }}
            .card {{
                background: #171a21;
                border: 1px solid #2a2f3a;
                border-radius: 12px;
                padding: 18px;
            }}
            .price {{ font-size: 26px; font-weight: bold; }}
            .score {{ font-size: 30px; font-weight: bold; }}
            table {{
                width: 100%;
                border-collapse: collapse;
                background: #171a21;
                border-radius: 12px;
                overflow: hidden;
                margin-bottom: 28px;
            }}
            th, td {{
                padding: 10px;
                border-bottom: 1px solid #2a2f3a;
                text-align: left;
                font-size: 14px;
            }}
            th {{ background: #20242d; }}
            .chart {{ background: #171a21; border-radius: 12px; padding: 10px; margin-bottom: 24px; }}
        </style>
    </head>
    <body>
        <h1>Dzengi Bearish Monitor</h1>
        <div class="grid">{cards}</div>

        <h2>Открытые сигналы</h2>
        <table>
            <thead>
                <tr>
                    <th>Символ</th><th>Таймфрейм</th><th>Score</th>
                    <th>Вход</th><th>Цель</th><th>Отмена</th><th>Статус</th>
                </tr>
            </thead>
            <tbody>{signal_rows}</tbody>
        </table>

        <h2>Результаты проверки</h2>
        <table>
            <thead>
                <tr>
                    <th>Символ</th><th>Таймфрейм</th><th>Результат</th>
                    <th>Вход</th><th>Финальная цена</th><th>Изменение</th><th>Примечание</th>
                </tr>
            </thead>
            <tbody>{result_rows}</tbody>
        </table>

        <h2>Графики</h2>
        {''.join(f'<div class="chart">{figure}</div>' for figure in figures)}
    </body>
    </html>
    """

    OUTPUT_FILE.write_text(html, encoding="utf-8")
    print(f"HTML-отчёт создан: {OUTPUT_FILE}")


if __name__ == "__main__":
    build_report()
