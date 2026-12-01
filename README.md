# Dzengi Bearish Monitor

Инструмент анализирует рыночные данные **только с Dzengi**, предупреждает
о возможном понижении и сохраняет торговые позиции для последующей проверки
качества анализа.

## Установка

```bash
python -m venv .venv
source .venv/bin/activate  # Linux/macOS
.venv\Scripts\activate    # Windows

pip install -r requirements.txt
```

## Настройка

1. Скопируй `.env.example` в `.env`.
2. Заполни `DZENGI_API_KEY` и `DZENGI_API_SECRET`.
3. Укажи символы:

```env
DZENGI_SYMBOLS=BTC/USD,ETH/USD
```

4. Запусти:

```bash
python monitor.py
```

## Учёт торговых позиций

Каждый значимый сигнал сохраняется в `positions.csv`.

В файле хранятся:

- символ;
- время сигнала;
- bearish score;
- цена входа;
- поддержка и сопротивление;
- вероятные нижняя и верхняя границы;
- stop loss и take profit;
- причины сигнала;
- горизонт оценки в свечах;
- фактические minimum, maximum и final price;
- результат анализа: верный, ошибочный или ожидающий проверки.

После каждого запуска `monitor.py` инструмент проверяет открытые позиции
по свежим свечам Dzengi и записывает результат в `signal_results.csv`.

| analysis_correct | Значение |
|---|---|
| yes | Цена достигла нижней границы или stop loss: медвежий сценарий подтвердился |
| no | Цена достигла верхней границы или take profit: сценарий понижения не подтвердился |
| pending | Границы ещё не достигнуты |

Отчёт по качеству сигналов выводится в консоль после каждой проверки.

## Деплой на GitHub Actions

Инструмент можно запускать по расписанию через GitHub Actions.

1. Загрузи проект в приватный GitHub-репозиторий.
2. Открой **Settings → Secrets and variables → Actions → New repository secret**.
3. Добавь секреты:
   - `DZENGI_API_KEY`
   - `DZENGI_API_SECRET`
   - `DZENGI_BASE_URL`
   - `DZENGI_SYMBOLS`
   - `DZENGI_INTERVAL`
   - `DZENGI_LIMIT`
   - `ALERT_THRESHOLD`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
4. Workflow находится в `.github/workflows/monitor.yml`.
5. По умолчанию запуск происходит каждые 15 минут по UTC.
6. Результаты `history.csv`, `positions.csv`, `signal_results.csv` и график коммитятся обратно в репозиторий.

Важно: cron в GitHub Actions может запускаться с задержкой в несколько минут.
Не используй его для исполнения сделок в реальном времени без дополнительной
инфраструктуры и контроля рисков.
