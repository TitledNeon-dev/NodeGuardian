# Документация проекта

- План проекта и техническое задание — `../../План_проекта_ИИ-ассистент.docx`
  (в папке проекта `C:\proect`), исходники документа — `../build/`.
- Схемы — `../../diagrams/`:
  - `tree.png` / `tree.svg` — рисунок 1, граф-дерево инфраструктуры;
  - `request_flow.png` / `request_flow.svg` — рисунок 2, обработка запроса.

## Реализованные этапы (0–9)

- **Этап 0 — основа:** структура проекта, `app/config.py`, контракт `Tool` (`app/tools/base.py`),
  контракт ядра `handle_message()` (`app/core/assistant.py`), точка входа `app/main.py`.
- **Этап 1 — хранилище:** таблицы SQLAlchemy (`users`, `messages`, `tasks`, `agents`,
  `metrics`, `alerts`, `login_codes`, `app_settings`) и функции доступа (`app/storage/db.py`,
  `app/storage/security.py`).
- **Этап 2 — ядро:** универсальный клиент LLM (`app/core/claude_client.py`: Anthropic SDK
  и любой OpenAI-совместимый API через `LLM_BASE_URL` с получением списка моделей с ключа),
  системный промпт (`app/core/prompts.py`), память с очисткой окна и авторезюмированием
  (`app/core/memory.py`), ограничение частоты, очередь подтверждения опасных действий и
  консольный чат (`app/core/cli.py`).
- **Этап 3 — инструменты мониторинга:** `get_system_status`, `list_top_processes`,
  `check_website`, `ping_host`, `run_script` и `scripts_whitelist/cleanup_temp.py`.
- **Этап 4 — Telegram-бот:** `app/bot/` (`AllowListMiddleware`, команды `/start`, `/help`,
  `/status`, `/model`, `/tasks`, `/login`, `/new`, постраничный выбор модели inline-кнопками,
  кнопки подтверждения опасных действий, индикатор «печатает…»).
- **Этап 5 — автоматизация:** `app/automation/` (`TaskScheduler` на APScheduler с
  восстановлением из БД, `AlertManager` без ИИ с антиспамом 30 мин и уведомлениями о
  восстановлении, ежедневные отчёты `reports.py`, инструменты в `app/tools/tasks.py`).
- **Этап 6 — удалённый мониторинг:** `agent/agent.py`, `app/tools/agents.py` (`list_agents`,
  `get_remote_metrics`, CLI регистрации агентов) и защищённый Bearer-токеном `POST /api/metrics`.
- **Этап 7 — веб-интерфейс:** `app/web/` (`auth.py`, `server.py`, неоновый стеклянный UI
  в `app/web/static/` со страницами `/login`, `/` и `/dashboard` на Chart.js).
- **Этап 8 — безопасность и тесты:** полный набор тестов в `tests/` (ядро, хранилище,
  все 12 инструментов, алерты и планировщик, бот, веб-авторизация, чат, метрики агентов).
- **Этап 9 — развёртывание:** `Dockerfile`, `docker-compose.yml`, `.dockerignore`,
  оркестрация всех сервисов в `app/main.py`.

## Соглашения

- Комментарии и docstring на русском, код по PEP 8, подсказки типов.
- Ввод-вывод асинхронный; медленные вызовы (`psutil`) — через `asyncio.to_thread`.
- Время в базе хранится в UTC без часового пояса, при выводе переводится в `TIMEZONE`.
