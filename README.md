# NodeGuardian

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![aiogram](https://img.shields.io/badge/Telegram-aiogram%203-26A5E4?logo=telegram&logoColor=white)
![FastAPI](https://img.shields.io/badge/Web-FastAPI-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/DB-SQLite%20%2B%20SQLAlchemy%202-003B57?logo=sqlite&logoColor=white)

**NodeGuardian** — интеллектуальный цифровой ассистент для мониторинга серверов, удалённых компьютеров и автоматизации задач. Работает одновременно через **Telegram-бот** и **веб-панель** на едином асинхронном ядре с общей историей диалогов.

Ассистент понимает обычную речь, сам выбирает нужные Python-инструменты через механизм `tool use`, отвечает только реальными данными с датчиков и присылает автоматические предупреждения о сбоях.

---

## Возможности

- **Универсальный LLM-клиент:** поддержка официального Anthropic API и любого OpenAI-совместимого провайдера через `LLM_BASE_URL` (DeepSeek, OpenRouter, Qwen, Ollama и др.) + смена модели на лету прямо из Telegram (`/model`) и веб-панели.
- **Telegram-бот (`aiogram 3`):**
  - нативная потоковая анимация ответов (`sendMessageDraft`) с отображением статуса инструментов в реальном времени;
  - цветные inline-кнопки (`primary` / `success` / `danger`) и копирование кода входа в одно касание (`CopyTextButton`);
  - команды `/start`, `/status` (карточка со шкалами и обновлением на месте), `/model`, `/tasks`, `/alerts`, `/login`, `/new`, `/help`.
- **Веб-панель (`FastAPI` + `Chart.js`):**
  - вход по одноразовому 6-значному коду из `/login` (TTL 5 минут, подписанная `HttpOnly` cookie);
  - чат с живой синхронизацией Telegram ↔ Web без перезагрузки страницы и бейджами вызванных инструментов;
  - дашборд с 24-часовыми графиками нагрузки локального сервера и удалённых агентов, процессами, задачами и алертами;
  - поддержка работы на подпути за Nginx HTTPS (`WEB_BASE_PATH`, например `/panel`).
- **Автоматизация и алерты (работают даже без LLM):**
  - планировщик `APScheduler` с восстановлением задач из SQLite после перезапуска;
  - правила алертов: CPU > 90 % дольше 5 минут, диск > 90 %, агент молчит > 3 минут, отслеживаемый сайт не отвечает 2 проверки подряд; антиспам 30 минут и уведомления о восстановлении;
  - ежедневные сводки и автоматический горячий бэкап базы SQLite раз в сутки (`data/backups/`).
- **Удалённый мониторинг:** лёгкий автономный агент `agent/agent.py` для Windows и Linux, отправляющий метрики на `POST /api/metrics` с Bearer-токеном.

---

## Архитектура

### Устройство системы
![Архитектура NodeGuardian](docs/diagrams/tree.png)

### Обработка запроса (`tool use`)
![Схема обработки запроса](docs/diagrams/request_flow.png)

---

## Инструменты ассистента (14 встроенных)

| Инструмент | Назначение | Подтверждение |
|---|---|---|
| `get_system_status` | Загрузка CPU, RAM, диска и uptime сервера | нет |
| `list_top_processes` | Топ ресурсоёмких процессов по CPU или памяти | нет |
| `check_website` | HTTP-статус и время ответа сайта | нет |
| `ping_host` | Доступность хоста в сети (без shell) | нет |
| `list_agents` | Список удалённых ПК и статус связи | нет |
| `get_remote_metrics` | Последние и средние метрики удалённого ПК | нет |
| `get_alerts` | История автоматических предупреждений | нет |
| `create_reminder` | Напоминание на точное или относительное время | нет |
| `schedule_report` | Ежедневная сводка по расписанию | нет |
| `list_tasks` | Список активных задач, напоминаний и сайтов | нет |
| `watch_site` | Постоянный мониторинг доступности сайта | нет |
| `unwatch_site` | Отключение мониторинга сайта | нет |
| `cancel_task` | Отмена задачи | **да (кнопка)** |
| `run_script` | Запуск скрипта из `scripts_whitelist/` | **да (кнопка)** |

---

## Быстрый старт

### Windows

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Заполните `.env` (токен бота и ключ LLM API) и запустите:

```powershell
python -m app.main           # веб-панель + планировщик + Telegram-бот (или start.bat)
python -m app.main --check   # проверка настроек, БД и инструментов
python -m app.core.cli       # консольный чат для отладки (или cli.bat)
python -m app.web.auth code  # одноразовый код входа в веб без Telegram (или web_code.bat)
```

### Linux / Docker

```bash
cp .env.example .env
# заполните .env
docker compose up -d --build
```

Или нативно через `systemd`: создайте `.venv`, установите `requirements.txt` и запустите `.venv/bin/python -m app.main`. Для внешнего HTTPS-доступа используйте Nginx или Caddy в качестве обратного прокси.

---

## Подключение удалённого агента

1. Зарегистрируйте агент на сервере (или нажмите **«+ Агент»** на `/dashboard`):
   ```bash
   python -m app.tools.agents register home-pc
   ```
2. На наблюдаемом компьютере установите `httpx` и `psutil`, задайте переменные и запустите:
   ```bash
   ASSISTANT_URL=https://your-domain.example/panel/api/metrics
   AGENT_TOKEN=agt_...
   python agent/agent.py
   ```
   Также агент автоматически подхватывает файл `agent/.agent.env` рядом со скриптом. Для разовой проверки: `python agent/agent.py --once`.

---

## Настройки (`.env`)

| Переменная | Назначение |
|---|---|
| `TELEGRAM_BOT_TOKEN` | токен бота от `@BotFather` |
| `TELEGRAM_PROXY` | опциональный прокси для `api.telegram.org` |
| `LLM_PROVIDER` | `auto`, `anthropic` или `openai` (OpenAI-совместимый) |
| `LLM_API_KEY` | ключ LLM API (если пусто — используется `ANTHROPIC_API_KEY`) |
| `LLM_BASE_URL` | базовый URL API (пусто = официальный адрес) |
| `ANTHROPIC_API_KEY` | ключ Anthropic API (для прямой работы с Claude) |
| `ALLOWED_TELEGRAM_IDS` | белый список Telegram ID через запятую (пусто = закрыто всем) |
| `MAIN_MODEL`, `FAST_MODEL` | модели по умолчанию (можно менять на лету через `/model`) |
| `WEB_SECRET_KEY` | секрет подписи сессионных cookie |
| `WEB_HOST`, `WEB_PORT` | локальный адрес и порт веб-сервера (по умолчанию `127.0.0.1:8000`) |
| `WEB_BASE_PATH` | подпуть за обратным прокси (например, `/panel`; пусто = `/`) |
| `WEB_PUBLIC_URL` | публичный URL панели для ссылок в боте |
| `DATABASE_URL` | адрес SQLite (`sqlite+aiosqlite:///data/assistant.db`) |
| `TIMEZONE` | часовой пояс для напоминаний, отчётов и графиков |

---

## Безопасность

- Доступ к боту строго по белому списку `ALLOWED_TELEGRAM_IDS`.
- Все секреты хранятся только в `.env` (добавлен в `.gitignore`) и не попадают в логи.
- Произвольные команды ОС запрещены; скрипты запускаются только из `scripts_whitelist/` с проверкой пути и подтверждением кнопкой.
- Коды входа в веб и токены агентов хранятся в БД исключительно в виде SHA-256 хэшей.

## Тестирование

```bash
python -m pytest -v
```

Все внешние вызовы LLM и сети в тестах подменяются заглушками; каждый тест использует изолированную временную базу SQLite.
