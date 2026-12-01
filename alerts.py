# -*- coding: utf-8 -*-
"""
Telegram-уведомления.
"""

import os
from typing import Dict

import requests


def send_telegram(message: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")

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


def format_alert(symbol: str, result: Dict) -> str:
    return (
        f"<b>⚠️ Возможное понижение: {symbol}</b>\n"
        f"Score: <b>{result['bearish_score']:.0f}/100</b>\n"
        f"Цена: <b>{result['price']:.6g}</b>\n\n"
        f"Поддержка: <code>{result['support']:.6g}</code>\n"
        f"Сопротивление: <code>{result['resistance']:.6g}</code>\n"
        f"Вероятная нижняя граница: <code>{result['expected_down_level']:.6g}</code>\n"
        f"Вероятная верхняя граница: <code>{result['expected_up_level']:.6g}</code>\n\n"
        f"Стоп-лосс: <code>{result['stop_loss_level']:.6g}</code>\n"
        f"Тейк-профит: <code>{result['take_profit_level']:.6g}</code>\n\n"
        f"RSI: {result['rsi']:.1f}\n"
        f"Изменение 24ч: {result['change_24h']:.2f}%\n"
        f"Дисбаланс стакана: {result['book_imbalance']:.2f}\n\n"
        f"<i>Причины:</i>\n{result['reasons']}"
    )
