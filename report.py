# -*- coding: utf-8 -*-
"""Генератор HTML-дашборда (docs/index.html) из SQLite."""

import html
import json
import math
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import pandas as pd

import storage

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "docs"
OUTPUT_FILE = OUTPUT_DIR / "index.html"

FACTORS = [
    ("f_trend", "Тренд"), ("f_momentum", "Импульс"), ("f_volume", "Объём"),
    ("f_structure", "Структура"), ("f_orderbook", "Стакан"),
    ("f_volatility", "Волатильность"), ("f_context", "Контекст BTC/ETH"),
]
BULLISH_FACTORS = [
    ("f_bull_trend", "Тренд"), ("f_bull_momentum", "Импульс"),
    ("f_bull_volume", "Объём"), ("f_bull_structure", "Структура"),
    ("f_bull_orderbook", "Стакан"), ("f_bull_volatility", "Волатильность"),
]
BULLISH_FACTOR_COLUMNS = {label: column for column, label in BULLISH_FACTORS}


def fmt(value, spec=".6g", suffix=""):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    try:
        return f"{value:{spec}}{suffix}"
    except (TypeError, ValueError):
        return html.escape(str(value))


def score_color(value, alert_threshold):
    try:
        score = float(value)
        threshold = float(alert_threshold)
    except (TypeError, ValueError):
        return "#9aa0aa"
    if not math.isfinite(score) or not math.isfinite(threshold):
        return "#9aa0aa"

    score = min(100.0, max(0.0, score))
    threshold = min(100.0, max(0.01, threshold))
    if score >= threshold:
        return "#ff0000"

    low, middle, high = (255, 255, 255), (255, 255, 0), (255, 0, 0)
    midpoint = threshold / 2
    start, end, position = (low, middle, score / midpoint) if score <= midpoint else (
        middle, high, (score - midpoint) / midpoint
    )
    rgb = tuple(round(a + (b - a) * position) for a, b in zip(start, end))
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def score_alert_thresholds():
    with (BASE_DIR / "config.json").open(encoding="utf-8") as file:
        settings = json.load(file)
    thresholds = {}
    for key, env_name in (
        ("alert_threshold", "ALERT_THRESHOLD"),
        ("bullish_alert_threshold", "BULLISH_ALERT_THRESHOLD"),
    ):
        value = os.getenv(env_name, "").strip() or settings.get(key, 70)
        threshold = float(value)
        if not math.isfinite(threshold) or not 0 < threshold <= 100:
            raise ValueError(f"{env_name} должен быть больше 0 и не больше 100")
        thresholds[key] = threshold
    return thresholds


def visible_scores(bearish_score, bullish_score):
    def valid_score(value):
        try:
            score = float(value)
        except (TypeError, ValueError):
            return None
        return score if math.isfinite(score) else None

    bearish_score = valid_score(bearish_score)
    bullish_score = valid_score(bullish_score)
    if bearish_score is None:
        return [("Бычий score", bullish_score, True)] if bullish_score is not None else []
    if bullish_score is None:
        return [("Медвежий score", bearish_score, False)]

    bearish_display = int(round(bearish_score))
    bullish_display = int(round(bullish_score))
    if bearish_display == bullish_display:
        return [
            ("Медвежий score", bearish_score, False),
            ("Бычий score", bullish_score, True),
        ]
    if bearish_display > bullish_display:
        return [("Медвежий score", bearish_score, False)]
    return [("Бычий score", bullish_score, True)]


def factor_layers(row):
    layers = []
    for bearish_column, label in FACTORS:
        values = []
        for column, is_bullish in (
            (bearish_column, False),
            (BULLISH_FACTOR_COLUMNS.get(label), True),
        ):
            if column is None:
                continue
            value = row.get(column)
            if value is None or pd.isna(value):
                continue
            value = float(value)
            if math.isfinite(value):
                values.append((value, is_bullish))
        layers.extend(
            (label, value, is_bullish)
            for value, is_bullish in sorted(
                values,
                key=lambda factor: factor[0],
                reverse=True,
            )
        )
    return layers


def fmt_datetime(value):
    if value is None or pd.isna(value):
        return "—"
    try:
        timestamp = pd.to_datetime(value, utc=True)
        return timestamp.strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError):
        return html.escape(str(value))


def read(query, params=()):
    with closing(sqlite3.connect(storage.DB_PATH)) as conn:
        return pd.read_sql_query(query, conn, params=params)


def active_symbols():
    with (BASE_DIR / "config.json").open(encoding="utf-8") as file:
        symbols = json.load(file).get("symbols", [])
    extra_symbols = os.getenv("DZENGI_SYMBOLS", "").strip()
    if extra_symbols:
        symbols.extend(symbol.strip() for symbol in extra_symbols.split(",") if symbol.strip())
    active = {unquote(str(symbol)).strip().upper() for symbol in symbols}
    if not active:
        raise ValueError("Нет активных символов в DZENGI_SYMBOLS или config.json")
    return active


def filter_active_symbols(frame, active):
    if frame.empty or "symbol" not in frame.columns:
        return frame
    names = frame["symbol"].map(lambda symbol: unquote(str(symbol)).strip().upper())
    return frame[names.isin(active)].copy()


def build_report():
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots

    storage.init_db()
    OUTPUT_DIR.mkdir(exist_ok=True)
    active = active_symbols()
    score_thresholds = score_alert_thresholds()

    snaps = read(
        "SELECT * FROM analysis_snapshots WHERE price IS NOT NULL AND f_trend IS NOT NULL "
        "ORDER BY created_at"
    )
    snaps = filter_active_symbols(snaps, active)

    signals = read("SELECT * FROM signals WHERE target_1 IS NOT NULL ORDER BY created_at DESC")
    results = read("SELECT * FROM signal_results WHERE bars_checked IS NOT NULL ORDER BY checked_at DESC LIMIT 50")
    trades = read("SELECT * FROM execution_orders ORDER BY created_at DESC LIMIT 200")
    perf = storage.performance_by_group()
    base = storage.baseline_rates()
    calibration = storage.score_calibration(active)
    holdout = storage.holdout_report(active)
    total = storage.performance_report(active)
    signals = filter_active_symbols(signals, active)
    results = filter_active_symbols(results, active)
    trades = filter_active_symbols(trades, active)
    perf = filter_active_symbols(perf, active)
    base = filter_active_symbols(base, active)

    latest = snaps.groupby("symbol", as_index=False).tail(1)

    cards, charts = "", ""
    for _, r in latest.iterrows():
        name = unquote(r["symbol"])
        score = r["bearish_score"]
        score_cards = ""
        for label, value, is_bullish in visible_scores(score, r.get("bullish_score")):
            threshold_key = (
                "bullish_alert_threshold" if is_bullish else "alert_threshold"
            )
            score_cards += (
                f'<p class="big" style="color:{score_color(value, score_thresholds[threshold_key])}">'
                f'{label}: {fmt(value, ".0f")}/100</p>'
            )
        cards += (
            f'<div class="card"><h3>{html.escape(name)}</h3>'
            f'<p class="big">{fmt(r["price"])}</p>'
            f'{score_cards}'
            f'<p>{html.escape(str(r["signal"]))}</p>'
            f'<p>Подтверждён: {"да" if r["confirmed"] else "нет"} | RSI {fmt(r["rsi"], ".1f")}</p>'
            f'<p class="muted">{html.escape(str(r["reasons"]))}</p></div>'
        )

        data = snaps[snaps["symbol"] == r["symbol"]].tail(500)
        x = pd.to_datetime(data["created_at"])

        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.65, 0.35], vertical_spacing=0.07)
        fig.add_trace(go.Scatter(x=x, y=data["price"], name="Цена", line=dict(color="#42a5f5", width=2)), row=1, col=1)
        fig.add_trace(go.Scatter(x=x, y=data["support"], name="Поддержка", line=dict(color="#66bb6a", dash="dot")), row=1, col=1)
        fig.add_trace(go.Scatter(x=x, y=data["resistance"], name="Сопротивление", line=dict(color="#ffa726", dash="dot")), row=1, col=1)
        fig.add_trace(go.Scatter(x=x, y=data["bearish_score"], name="Bearish score",
                                 line=dict(color="#ef5350", width=2), fill="tozeroy",
                                 fillcolor="rgba(239,83,80,0.15)"), row=2, col=1)
        if "bullish_score" in data.columns:
            fig.add_trace(go.Scatter(
                x=x,
                y=data["bullish_score"],
                name="Bullish score",
                line=dict(color="#66bb6a", width=2),
            ), row=2, col=1)
        fig.update_yaxes(range=[0, 100], title_text="Score", row=2, col=1)
        fig.update_layout(title=f"{name}: цена и направленные score", height=560,
                          template="plotly_dark", hovermode="x unified")
        charts += f'<div class="chart">{fig.to_html(full_html=False, include_plotlyjs=False)}</div>'

        layers = factor_layers(r)
        if layers:
            bar = go.Figure()
            shown_legends = set()
            for label, value, is_bullish in layers:
                direction = "Бычьи факторы" if is_bullish else "Медвежьи факторы"
                bar.add_trace(go.Bar(
                    x=[value],
                    y=[label],
                    orientation="h",
                    name=direction,
                    legendgroup=direction,
                    showlegend=direction not in shown_legends,
                    marker=dict(
                        color="#66bb6a" if is_bullish else "#ef5350",
                        opacity=0.85,
                    ),
                    hovertemplate=f"{label}: %{{x:.2f}}<extra>{direction}</extra>",
                ))
                shown_legends.add(direction)
            bar.update_layout(
                title=f"{name}: медвежьи и бычьи факторы (0–1)",
                height=380,
                template="plotly_dark",
                xaxis=dict(range=[0, 1]),
                barmode="overlay",
                bargap=0.35,
            )
            charts += f'<div class="chart">{bar.to_html(full_html=False, include_plotlyjs=False)}</div>'

    open_rows = ""
    for _, s in signals[signals["status"] == "open"].iterrows():
        open_rows += (
            f"<tr><td>{html.escape(unquote(s['symbol']))}</td><td>{s['interval']}</td>"
            f"<td>{html.escape(str(s.get('direction') or 'short'))}</td>"
            f"<td>{html.escape(str(s.get('strategy') or 'bearish_score'))}</td>"
            f"<td>{fmt(s.get('score') if not pd.isna(s.get('score')) else s.get('bearish_score'), '.0f')}</td>"
            f"<td>{fmt(s['entry_price'])}</td>"
            f"<td>{fmt(s['target_1'])}</td><td>{fmt(s['target_2'])}</td>"
            f"<td>{fmt(s['invalidation_level'])}</td></tr>"
        )

    trade_status_labels = {
        "active": "Активна",
        "submitting": "Отправляется",
        "unknown": "Неизвестен — нужна сверка",
        "accepted": "Заявка принята — ждёт сверки",
        "filled": "Исполнена — ждёт позиции",
        "reconcile": "Не найдена на бирже — нужна сверка",
    }
    active_trade_rows = ""
    pending_trade_rows = ""
    closed_trade_rows = ""
    for _, trade in trades.iterrows():
        status = str(trade["status"] or "")
        status_label = html.escape(trade_status_labels.get(status, status))
        symbol = html.escape(unquote(str(trade["symbol"])))
        environment = html.escape(str(trade["environment"] or "—"))
        quantity = trade.get("executed_quantity")
        if pd.isna(quantity):
            quantity = trade.get("quantity")
        entry = trade.get("actual_entry_price")
        if pd.isna(entry):
            entry = trade.get("entry_price")

        if status == "active":
            active_trade_rows += (
                f"<tr><td>{symbol}</td><td>{environment}</td><td>{html.escape(str(trade['side']))}</td>"
                f"<td>{fmt(quantity)}</td><td>{fmt(entry)}</td><td>{fmt(trade['stop_loss'])}</td>"
                f"<td>{fmt(trade['take_profit'])}</td><td>{fmt(trade['leverage'], '.0f')}×</td>"
                f"<td>{status_label}</td></tr>"
            )
        elif status == "closed":
            closed_trade_rows += (
                f"<tr><td>{symbol}</td><td>{environment}</td><td>{fmt_datetime(trade['created_at'])}</td>"
                f"<td>{fmt_datetime(trade['closed_at'])}</td><td>{fmt(quantity)}</td><td>{fmt(entry)}</td>"
                f"<td>{fmt(trade['close_price'])}</td><td>{fmt(trade['realized_pnl_usd'], '.2f', ' USD')}</td>"
                f"<td>{fmt(trade['fees_usd'], '.2f', ' USD')}</td>"
                f"<td>{html.escape(str(trade['exchange_status'] or 'CLOSED'))}</td></tr>"
            )
        elif status in trade_status_labels:
            pending_trade_rows += (
                f"<tr><td>{symbol}</td><td>{environment}</td><td>{fmt_datetime(trade['created_at'])}</td>"
                f"<td>{html.escape(str(trade['side']))}</td><td>{fmt(trade['quantity'])}</td>"
                f"<td>{status_label}</td></tr>"
            )

    active_trade_rows = active_trade_rows or '<tr><td colspan="9">Нет активных сделок бота</td></tr>'
    pending_trade_section = (
        f"<h3>Заявки, ожидающие сверки</h3><table><thead><tr><th>Символ</th><th>Режим</th>"
        f"<th>Создана</th><th>Сторона</th><th>План. объём</th><th>Статус</th></tr></thead>"
        f"<tbody>{pending_trade_rows}</tbody></table>"
        if pending_trade_rows
        else ""
    )
    closed_trade_rows = closed_trade_rows or '<tr><td colspan="10">История закрытых сделок бота пока пуста</td></tr>'

    res_rows = ""
    colors = {"yes": "#66bb6a", "no": "#ef5350", "timeout": "#ffa726", "ambiguous": "#9e9e9e"}
    for _, s in results.iterrows():
        c = colors.get(s["analysis_correct"], "#9e9e9e")
        res_rows += (
            f"<tr><td>{html.escape(unquote(s['symbol']))}</td><td>{s['interval']}</td>"
            f"<td>{html.escape(str(s.get('direction') or 'short'))}</td>"
            f"<td>{html.escape(str(s.get('strategy') or 'bearish_score'))}</td>"
            f"<td style='color:{c}'>{html.escape(str(s['analysis_correct']))}</td>"
            f"<td>{fmt(s['entry_price'])}</td><td>{fmt(s['exit_price'])}</td>"
            f"<td>{fmt(s['final_price'])}</td>"
            f"<td>{fmt(s['price_change_pct'], '.2f', '%')}</td>"
            f"<td>{fmt(s['gross_return_pct'], '.2f', '%')}</td>"
            f"<td>{fmt(s['net_return_pct'], '.2f', '%')}</td>"
            f"<td>{fmt(s['max_drop_pct'], '.2f', '%')}</td><td>{fmt(s['max_rise_pct'], '.2f', '%')}</td>"
            f"<td>{html.escape(str(s['result_note']))}</td></tr>"
        )

    perf_rows = ""
    if not perf.empty:
        merged = perf.merge(
            base,
            on=["symbol", "interval", "direction", "strategy"],
            how="left",
        )
        for _, p in merged.iterrows():
            decided = int(p["yes"] + p["no"] + p["timeout"])
            win = p["yes"] / decided * 100 if decided else None
            perf_rows += (
                f"<tr><td>{html.escape(unquote(p['symbol']))}</td><td>{p['interval']}</td>"
                f"<td>{html.escape(str(p['direction']))}</td>"
                f"<td>{html.escape(str(p['strategy']))}</td>"
                f"<td>{int(p['yes'])}</td><td>{int(p['no'])}</td><td>{int(p['timeout'])}</td>"
                f"<td>{int(p['ambiguous'])}</td><td>{fmt(win, '.1f', '%')}</td>"
                f"<td>{fmt(p.get('baseline_win_rate'), '.1f', '%')}</td>"
                f"<td>{fmt(p['avg_change_pct'], '.2f', '%')}</td>"
                f"<td>{fmt(p.get('avg_net_return_pct'), '.2f', '%')}</td>"
                f"<td>{fmt(p.get('baseline_avg_net_return_pct'), '.2f', '%')}</td></tr>"
            )

    calibration_rows = ""
    for _, row in calibration.iterrows():
        calibration_rows += (
            f"<tr><td>{html.escape(str(row['score_band']))}</td>"
            f"<td>{int(row['signals'])}</td><td>{int(row['target_hits'])}</td>"
            f"<td>{int(row['stops'])}</td><td>{int(row['timeouts'])}</td>"
            f"<td>{int(row['ambiguous'])}</td>"
            f"<td>{fmt(row['hit_rate_pct'], '.1f', '%')}</td></tr>"
        )

    holdout_rate = (
        f"{holdout['target_rate_pct']:.1f}% "
        f"(95% CI {holdout['ci_low_pct']:.1f}–{holdout['ci_high_pct']:.1f}%)"
        if holdout["target_rate_pct"] is not None
        else "—"
    )
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    page = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Dzengi Market Monitor</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>
body{{font-family:Arial,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:24px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-bottom:28px}}
.card{{background:#171a21;border:1px solid #2a2f3a;border-radius:12px;padding:18px}}
.big{{font-size:26px;font-weight:bold;margin:6px 0}} .muted{{color:#9aa0aa;font-size:13px}}
table{{width:100%;border-collapse:collapse;background:#171a21;margin-bottom:28px}}
th,td{{padding:9px;border-bottom:1px solid #2a2f3a;text-align:left;font-size:13px}} th{{background:#20242d}}
.chart{{background:#171a21;border-radius:12px;padding:8px;margin-bottom:20px}}
</style></head><body>
<h1>Dzengi Market Monitor</h1>
<p class="muted">Обновлено: {now} | Win rate сигналов: {total['win_rate']}% (завершённых: {total['decided']}).
Это не финансовая рекомендация.</p>
<h2>Открытые сигналы</h2>
<table><thead><tr><th>Символ</th><th>ТФ</th><th>Направление</th><th>Стратегия</th>
<th>Score</th><th>Вход</th><th>Цель 1</th><th>Цель 2</th><th>Отмена</th></tr></thead>
<tbody>{open_rows}</tbody></table>
<h2>Активные сделки бота</h2>
<p class="muted">Показываются только сделки, созданные ботом и сверенные с Dzengi API.</p>
<table><thead><tr><th>Символ</th><th>Режим</th><th>Сторона</th><th>Открытый объём</th><th>Цена входа</th>
<th>Stop-loss</th><th>Take-profit</th><th>Плечо</th><th>Статус</th></tr></thead>
<tbody>{active_trade_rows}</tbody></table>
{pending_trade_section}
<h2>Прошедшие сделки бота</h2>
<table><thead><tr><th>Символ</th><th>Режим</th><th>Открыта</th><th>Закрыта</th><th>Объём</th>
<th>Цена входа</th><th>Цена выхода</th><th>Реализованный P&amp;L</th><th>Комиссия</th><th>Статус</th></tr></thead>
<tbody>{closed_trade_rows}</tbody></table>
<div class="grid">{cards}</div>
<h2>Результаты по символу и интервалу</h2>
<p class="muted">Baseline использует детерминированные неперекрывающиеся окна. До настройки
COMMISSION_PCT_PER_SIDE и SLIPPAGE_PCT доходность показана без торговых издержек.</p>
<table><thead><tr><th>Символ</th><th>ТФ</th><th>Направление</th><th>Стратегия</th>
<th>Цель</th><th>Стоп</th><th>Без исхода</th>
<th>Неоднозн.</th><th>Доля целей</th><th>Baseline</th><th>Ср. изм. цены</th>
<th>Ср. net доходность</th><th>Baseline net</th></tr></thead>
<tbody>{perf_rows}</tbody></table>
<h2>Результаты по диапазонам score</h2>
<p class="muted">Доля целей рассчитана только по сигналам с исходом «цель» или «стоп»;
это не вероятность и не прогноз будущей доходности.</p>
<table><thead><tr><th>Score</th><th>Сигналы</th><th>Цель</th><th>Стоп</th><th>Без исхода</th>
<th>Неоднозн.</th><th>Доля целей</th></tr></thead><tbody>{calibration_rows}</tbody></table>
<h2>Хронологический holdout</h2>
<p class="muted">Последние 30% завершённых сигналов не смешиваются с более ранними.
Train: {holdout['training_signals']}; holdout: {holdout['holdout_signals']};
исход «цель/стоп»: {holdout['resolved']}; цель: {holdout_rate}.
Интервал Уилсона показывает неопределённость малой выборки; это не гарантия
результата на будущих данных.</p>
<h2>Последние результаты</h2>
<table><thead><tr><th>Символ</th><th>ТФ</th><th>Направление</th><th>Стратегия</th>
<th>Итог</th><th>Вход</th><th>Выход</th><th>Финал</th><th>Изм.</th>
<th>Gross P&amp;L</th><th>Net P&amp;L</th>
<th>Макс. падение</th><th>Макс. рост</th><th>Примечание</th></tr></thead><tbody>{res_rows}</tbody></table>
<h2>Графики</h2>{charts}
</body></html>"""
    OUTPUT_FILE.write_text(page, encoding="utf-8")
    print(f"HTML-отчёт создан: {OUTPUT_FILE}")


if __name__ == "__main__":
    build_report()
