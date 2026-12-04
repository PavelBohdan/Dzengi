"""Telegram-уведомления."""

import html
import os
from typing import Dict  # noqa: UP035

import requests


def send_telegram(message: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        return response.status_code == 200
    except Exception:
        return False


def format_alert(symbol: str, r: Dict) -> str:
    return (
        f"<b>⚠️ Сигнал понижения: {html.escape(symbol)}</b>\n"
        f"Score: <b>{r['bearish_score']:.0f}/100</b> (подтверждён закрытой свечой)\n"
        f"Цена входа: <b>{r['price']:.6g}</b>\n\n"
        f"Поддержка: <code>{r['support']:.6g}</code>\n"
        f"Сопротивление: <code>{r['resistance']:.6g}</code>\n"
        f"Цель 1: <code>{r['target_1']:.6g}</code>\n"
        f"Цель 2: <code>{r['target_2']:.6g}</code>\n"
        f"Отмена сценария: <code>{r['invalidation_level']:.6g}</code>\n\n"
        f"RSI: {r['rsi']:.1f} | Изм. 24ч: {r['change_24h']:.2f}%\n"
        f"Дисбаланс стакана: {r['book_imbalance']:.2f}\n\n"
        f"<i>Причины:</i>\n{html.escape(r['reasons'])}"
    )


def format_directional_alert(symbol: str, signal: Dict) -> str:
    return (
        f"<b>📈 Бычий сигнал {html.escape(symbol)}</b>\n"
        f"Стратегия: <b>{html.escape(signal['strategy'])}</b> | "
        f"Score: <b>{signal['score']:.0f}/100</b>\n"
        f"Bullish score: <b>{signal['bullish_score']:.0f}/100</b>\n"
        f"Цена входа: <b>{signal['price']:.6g}</b>\n\n"
        f"Цель 1: <code>{signal['target_1']:.6g}</code>\n"
        f"Цель 2: <code>{signal['target_2']:.6g}</code>\n"
        f"Отмена сценария: <code>{signal['invalidation_level']:.6g}</code>\n\n"
        f"<i>Причины:</i>\n{html.escape(signal['reasons'])}"
    )
