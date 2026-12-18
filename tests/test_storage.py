"""Тесты хранилища (этап 1 плана, критерий готовности — tests/test_storage.py).

Проверяют, что база создаётся сама и все функции чтения и записи работают:
пользователи, история диалога, задачи, агенты, метрики, алерты и коды входа.
"""

from __future__ import annotations

from datetime import timedelta

from app.storage import db, utcnow


# ---------------------------------------------------------------- создание
async def test_tables_are_created_automatically(database: str):
    """База создаётся при первом запуске, без ручных миграций."""
    async with db.session() as session_db:
        users = await db.get_active_tasks(db=session_db)

    assert users == []


# --------------------------------------------------------------- пользователи
async def test_get_or_create_user_is_idempotent(database: str):
    """Повторный вызов возвращает того же пользователя, а не создаёт второго."""
    first = await db.get_or_create_user(111, "Иван")
    second = await db.get_or_create_user(111, "Иван")

    assert first.id == second.id
    assert second.name == "Иван"


async def test_user_name_can_be_updated(database: str):
    """Имя обновляется, если в Telegram оно изменилось."""
    await db.get_or_create_user(222, "Старое")
    user = await db.get_or_create_user(222, "Новое")

    assert user.name == "Новое"


async def test_get_user_by_id(database: str):
    """Пользователя можно найти по внутреннему id."""
    created = await db.get_or_create_user(333, "Пётр")

    found = await db.get_user_by_id(created.id)

    assert found is not None
    assert found.telegram_id == 333
    assert await db.get_user_by_id(999999) is None


# ------------------------------------------------------------------ история
async def test_history_keeps_order_and_supports_limit(database: str, user):
    """История возвращается в хронологическом порядке, даже если limit задан."""
    for number in range(5):
        await db.add_message(user.id, "telegram", "user", f"вопрос {number}")
        await db.add_message(user.id, "telegram", "assistant", f"ответ {number}")

    full = await db.get_history(user.id)
    last_four = await db.get_history(user.id, limit=4)

    assert [message.content_json for message in full][:2] == ["вопрос 0", "ответ 0"]
    assert len(last_four) == 4
    assert last_four[-1].content_json == "ответ 4"
    # Внутри выборки id идут по возрастанию: сообщения в прямом порядке.
    assert [message.id for message in last_four] == sorted(message.id for message in last_four)


async def test_history_can_be_filtered_by_channel(database: str, user):
    """История фильтруется по каналу, но каналы пишут в одну базу."""
    await db.add_message(user.id, "telegram", "user", "из телеграма")
    await db.add_message(user.id, "web", "user", "из браузера")

    telegram = await db.get_history(user.id, channel="telegram")

    assert len(telegram) == 1
    assert telegram[0].content_json == "из телеграма"


async def test_history_stores_blocks_of_assistant_reply(database: str, user):
    """Ответ ассистента сохраняется целиком — списком блоков (раздел 5.4)."""
    blocks = [{"type": "text", "text": "Готово"}, {"type": "tool_use", "id": "t1", "name": "get_system_status", "input": {}}]
    await db.add_message(user.id, "web", "assistant", blocks)

    [stored] = await db.get_history(user.id)

    assert stored.content_json == blocks
    assert stored.to_api() == {"role": "assistant", "content": blocks}


async def test_count_and_clear_history(database: str, user):
    """Команда /new очищает историю только своего пользователя."""
    await db.add_message(user.id, "telegram", "user", "раз")
    await db.add_message(user.id, "telegram", "assistant", "два")
    other = await db.get_or_create_user(444, "Другой")
    await db.add_message(other.id, "web", "user", "чужое")

    removed = await db.clear_history(user.id)

    assert removed == 2
    assert await db.count_messages(user.id) == 0
    assert await db.count_messages(other.id) == 1


# -------------------------------------------------------------------- задачи
async def test_add_list_and_cancel_task(database: str, user):
    """Задача создаётся, попадает в список и отменяется."""
    task = await db.add_task(
        user.id,
        "reminder",
        schedule={"at": "2026-12-16T20:00"},
        payload={"text": "сделать бэкап"},
    )

    active = await db.list_tasks(user.id)
    cancelled = await db.cancel_task(task.id, user.id)

    assert [item.id for item in active] == [task.id]
    assert cancelled is not None
    assert cancelled.active is False
    assert await db.list_tasks(user.id) == []
    assert len(await db.list_tasks(user.id, active_only=False)) == 1


async def test_cannot_cancel_foreign_task(database: str, user):
    """Чужую задачу отменить нельзя (раздел 9 плана)."""
    other = await db.get_or_create_user(555, "Чужой")
    task = await db.add_task(other.id, "report", schedule={"time": "08:00"})

    assert await db.cancel_task(task.id, user.id) is None
    assert len(await db.list_tasks(other.id)) == 1


async def test_get_active_tasks_for_scheduler(database: str, user):
    """Планировщик видит все активные задачи всех пользователей."""
    other = await db.get_or_create_user(666, "Второй")
    await db.add_task(user.id, "reminder", {"at": "2026-12-16T20:00"})
    await db.add_task(other.id, "report", {"time": "08:00"})

    active = await db.get_active_tasks()

    assert len(active) == 2


# ---------------------------------------------------- агенты и метрики
async def test_register_agent_updates_token(database: str):
    """Повторная регистрация агента обновляет хэш токена, а не создаёт дубль."""
    first = await db.register_agent("home-pc", "hash-1")
    second = await db.register_agent("home-pc", "hash-2")

    assert first.id == second.id
    assert second.token_hash == "hash-2"
    assert len(await db.list_agents()) == 1


async def test_add_metric_updates_last_seen(database: str):
    """Приём метрик отмечает время последней связи агента."""
    agent = await db.register_agent("school-server", "hash")

    await db.add_metric(agent.id, cpu=12.5, ram=48.0, disk=71.0)

    updated = await db.get_agent("school-server")
    assert updated is not None
    assert updated.last_seen is not None


async def test_metrics_average_and_empty_period(database: str):
    """Средние считаются по периоду; без данных возвращается пустой словарь."""
    agent = await db.register_agent("vm", "hash")
    assert await db.get_metrics_average(agent.id, hours=24) == {}

    await db.add_metric(agent.id, cpu=10.0, ram=20.0, disk=30.0)
    await db.add_metric(agent.id, cpu=30.0, ram=40.0, disk=50.0)

    average = await db.get_metrics_average(agent.id, hours=24)

    assert average == {"cpu": 20.0, "ram": 30.0, "disk": 40.0}
    assert await db.get_metrics_average(agent.id, hours=0) == {}


async def test_last_metric_and_recent_metrics(database: str):
    """Последний замер и ряд замеров за период."""
    agent = await db.register_agent("laptop", "hash")
    await db.add_metric(agent.id, cpu=1.0, ram=2.0, disk=3.0)
    await db.add_metric(agent.id, cpu=4.0, ram=5.0, disk=6.0)

    recent = await db.get_recent_metrics(agent.id, hours=24)
    last = await db.get_last_metric(agent.id)

    assert len(recent) == 2
    assert last is not None
    assert last.cpu == 4.0


async def test_purge_old_metrics(database: str):
    """Старые метрики удаляются, свежие остаются (хранить 30 дней)."""
    agent = await db.register_agent("old", "hash")
    await db.add_metric(agent.id, cpu=1.0, ram=1.0, disk=1.0)

    from app.storage.models import Metric

    async with db.session() as session_db:
        old = Metric(agent_id=agent.id, cpu=9.0, ram=9.0, disk=9.0)
        old.ts = utcnow() - timedelta(days=45)
        session_db.add(old)

    removed = await db.purge_old_metrics(days=30)

    assert removed == 1
    assert len(await db.get_recent_metrics(agent.id, hours=24 * 60)) == 1


# -------------------------------------------------------------------- алерты
async def test_alerts_flow(database: str):
    """Алерт записывается, находится по правилу и отмечается решённым."""
    alert = await db.add_alert("cpu_high", "95%")

    last = await db.get_last_alert("cpu_high")

    assert last is not None
    assert last.id == alert.id
    assert last.value == "95%"

    resolved = await db.resolve_alert(alert.id)

    assert resolved is not None
    assert resolved.resolved_at is not None


async def test_alerts_are_separated_by_agent(database: str):
    """Антиспам смотрит на алерты конкретного агента (раздел 7.4)."""
    agent = await db.register_agent("pc", "hash")
    await db.add_alert("cpu_high", "91%")
    await db.add_alert("cpu_high", "97%", agent_id=agent.id)

    server_alert = await db.get_last_alert("cpu_high")
    agent_alert = await db.get_last_alert("cpu_high", agent_id=agent.id)

    assert server_alert is not None and server_alert.agent_id is None
    assert agent_alert is not None and agent_alert.agent_id == agent.id
    assert len(await db.get_alerts(hours=24)) == 2


# ------------------------------------------------------------- коды входа
async def test_login_code_valid_until_expires(database: str, user):
    """Действующий код находится, просроченный — нет (живёт 5 минут)."""
    await db.add_login_code(user.id, "hash-valid", utcnow() + timedelta(minutes=5))
    await db.add_login_code(user.id, "hash-old", utcnow() - timedelta(minutes=1))

    valid = await db.find_login_code(user.id, "hash-valid")
    expired = await db.find_login_code(user.id, "hash-old")

    assert valid is not None
    assert expired is None


async def test_purge_expired_login_codes(database: str, user):
    """Просроченные коды удаляются."""
    await db.add_login_code(user.id, "hash-old", utcnow() - timedelta(minutes=1))
    await db.add_login_code(user.id, "hash-valid", utcnow() + timedelta(minutes=5))

    removed = await db.purge_expired_login_codes()
    await db.delete_login_codes(user.id)

    assert removed == 1
    assert await db.find_login_code(user.id, "hash-valid") is None
