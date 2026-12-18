"""База данных и функции доступа к ней (этап 1 плана).

Модуль отделяет работу с базой от остального кода: ядро и инструменты
вызывают готовые функции, а не пишут SQL. База — один файл SQLite,
создаётся автоматически при первом запуске (раздел 4 плана).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import PROJECT_ROOT, get_settings
from app.storage.models import (
    Agent,
    Alert,
    AppSetting,
    Base,
    LocalMetric,
    LoginCode,
    Message,
    Metric,
    Task,
    User,
    utcnow,
)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _sqlite_path(database_url: str) -> Path | None:
    """Путь к файлу базы, если адрес указывает на SQLite; иначе None."""
    prefix = "sqlite+aiosqlite:///"
    if not database_url.startswith(prefix):
        return None
    raw = database_url[len(prefix):]
    if not raw or raw == ":memory:":
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = (PROJECT_ROOT / path).resolve()
    return path


def _normalize_database_url(database_url: str) -> str:
    """Преобразует относительный путь SQLite в абсолютный относительно корня проекта."""
    sqlite_file = _sqlite_path(database_url)
    if sqlite_file is None:
        return database_url
    sqlite_file.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{sqlite_file.as_posix()}"


def init_engine(database_url: str | None = None) -> AsyncEngine:
    """Создаёт движок базы один раз и запоминает его.

    Для файла SQLite каталог создаётся заранее: иначе первый запуск
    на чистой машине упадёт с ошибкой «unable to open database file».
    """
    global _engine, _session_factory
    if _engine is not None:
        return _engine

    url = _normalize_database_url(database_url or get_settings().database_url)

    _engine = create_async_engine(url, future=True)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def engine() -> AsyncEngine:
    """Текущий движок; создаёт его при первом обращении."""
    return _engine or init_engine()


def session_factory() -> async_sessionmaker[AsyncSession]:
    """Фабрика сессий; создаёт движок при первом обращении."""
    if _session_factory is None:
        init_engine()
    assert _session_factory is not None
    return _session_factory


@asynccontextmanager
async def session() -> AsyncIterator[AsyncSession]:
    """Сессия на время блока с автоматическим откатом при ошибке."""
    async with session_factory()() as db:
        try:
            yield db
            await db.commit()
        except Exception:
            await db.rollback()
            raise


async def init_db(database_url: str | None = None) -> None:
    """Создаёт таблицы, если их ещё нет. Безопасно вызывать при каждом старте."""
    active = init_engine(database_url)
    async with active.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def reset_engine() -> None:
    """Закрывает движок и забывает его. Нужно для тестов и перезапуска."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


# ------------------------------------------------------------------ users
async def get_or_create_user(
    telegram_id: int,
    name: str = "",
    *,
    db: AsyncSession | None = None,
) -> User:
    """Находит пользователя по Telegram ID или создаёт нового."""
    if db is None:
        async with session() as own_db:
            return await get_or_create_user(telegram_id, name, db=own_db)

    user = await db.scalar(select(User).where(User.telegram_id == telegram_id))
    if user is None:
        user = User(telegram_id=telegram_id, name=name or f"user{telegram_id}")
        db.add(user)
        await db.flush()
    elif name and user.name != name:
        user.name = name
    await db.flush()
    return user


async def get_user_by_id(user_id: int, *, db: AsyncSession | None = None) -> User | None:
    """Пользователь по внутреннему id."""
    if db is None:
        async with session() as own_db:
            return await get_user_by_id(user_id, db=own_db)
    return await db.get(User, user_id)


# --------------------------------------------------------------- messages
async def add_message(
    user_id: int,
    channel: str,
    role: str,
    content: Any,
    *,
    db: AsyncSession | None = None,
) -> Message:
    """Добавляет сообщение в историю. Старые сообщения не изменяются."""
    if db is None:
        async with session() as own_db:
            return await add_message(user_id, channel, role, content, db=own_db)

    message = Message(user_id=user_id, channel=channel, role=role, content_json=content)
    db.add(message)
    await db.flush()
    return message


async def get_history(
    user_id: int,
    limit: int | None = None,
    *,
    channel: str | None = None,
    db: AsyncSession | None = None,
) -> list[Message]:
    """Последние сообщения пользователя в прямом хронологическом порядке.

    Если limit задан, возвращаются последние limit сообщений, но в том же
    порядке — их можно сразу отправлять в Claude API.
    """
    if db is None:
        async with session() as own_db:
            return await get_history(user_id, limit, channel=channel, db=own_db)

    limit = limit or get_settings().max_history_messages
    query = select(Message).where(Message.user_id == user_id)
    if channel is not None:
        query = query.where(Message.channel == channel)
    query = query.order_by(Message.id.desc()).limit(limit)

    rows = list((await db.scalars(query)).all())
    rows.reverse()
    return rows


async def count_messages(user_id: int, *, db: AsyncSession | None = None) -> int:
    """Сколько всего сообщений в истории пользователя."""
    if db is None:
        async with session() as own_db:
            return await count_messages(user_id, db=own_db)
    total = await db.scalar(select(func.count(Message.id)).where(Message.user_id == user_id))
    return int(total or 0)


async def clear_history(user_id: int, *, db: AsyncSession | None = None) -> int:
    """Начинает новый диалог: удаляет историю пользователя.

    Единственное место, где история сокращается: команда «/new».
    Возвращает число удалённых сообщений.
    """
    if db is None:
        async with session() as own_db:
            return await clear_history(user_id, db=own_db)
    result = await db.execute(delete(Message).where(Message.user_id == user_id))
    return int(result.rowcount or 0)


# ------------------------------------------------------------------ tasks
async def add_task(
    user_id: int,
    kind: str,
    schedule: dict[str, Any] | None,
    payload: dict[str, Any] | None = None,
    *,
    db: AsyncSession | None = None,
) -> Task:
    """Сохраняет напоминание или задачу по расписанию."""
    if db is None:
        async with session() as own_db:
            return await add_task(user_id, kind, schedule, payload, db=own_db)

    task = Task(user_id=user_id, kind=kind, schedule=schedule, payload=payload or {})
    db.add(task)
    await db.flush()
    return task


async def list_tasks(user_id: int, *, active_only: bool = True, db: AsyncSession | None = None) -> list[Task]:
    """Все задачи пользователя (по умолчанию только активные)."""
    if db is None:
        async with session() as own_db:
            return await list_tasks(user_id, active_only=active_only, db=own_db)

    query = select(Task).where(Task.user_id == user_id)
    if active_only:
        query = query.where(Task.active.is_(True))
    query = query.order_by(Task.id)
    return list((await db.scalars(query)).all())


async def get_active_tasks(*, db: AsyncSession | None = None) -> list[Task]:
    """Все активные задачи всех пользователей — для восстановления планировщика."""
    if db is None:
        async with session() as own_db:
            return await get_active_tasks(db=own_db)
    return list((await db.scalars(select(Task).where(Task.active.is_(True)).order_by(Task.id))).all())


async def cancel_task(task_id: int, user_id: int, *, db: AsyncSession | None = None) -> Task | None:
    """Отменяет задачу. Чужую задачу отменить нельзя: возвращается None."""
    if db is None:
        async with session() as own_db:
            return await cancel_task(task_id, user_id, db=own_db)

    task = await db.get(Task, task_id)
    if task is None or task.user_id != user_id:
        return None
    task.active = False
    await db.flush()
    return task


# ----------------------------------------------------------------- agents
async def register_agent(name: str, token_hash: str, *, db: AsyncSession | None = None) -> Agent:
    """Регистрирует удалённый компьютер; повторный вызов обновляет хэш токена."""
    if db is None:
        async with session() as own_db:
            return await register_agent(name, token_hash, db=own_db)

    agent = await db.scalar(select(Agent).where(Agent.name == name))
    if agent is None:
        agent = Agent(name=name, token_hash=token_hash)
        db.add(agent)
    else:
        agent.token_hash = token_hash
    await db.flush()
    return agent


async def get_agent(name: str, *, db: AsyncSession | None = None) -> Agent | None:
    """Удалённый компьютер по имени."""
    if db is None:
        async with session() as own_db:
            return await get_agent(name, db=own_db)
    return await db.scalar(select(Agent).where(Agent.name == name))


async def get_agent_by_token_hash(token_hash: str, *, db: AsyncSession | None = None) -> Agent | None:
    """Находит удалённый агент по SHA-256 хэшу токена."""
    if db is None:
        async with session() as own_db:
            return await get_agent_by_token_hash(token_hash, db=own_db)
    return await db.scalar(select(Agent).where(Agent.token_hash == token_hash))


async def list_agents(*, db: AsyncSession | None = None) -> list[Agent]:
    """Все удалённые компьютеры."""
    if db is None:
        async with session() as own_db:
            return await list_agents(db=own_db)
    return list((await db.scalars(select(Agent).order_by(Agent.name))).all())


# ---------------------------------------------------------------- metrics
async def add_metric(
    agent_id: int,
    cpu: float,
    ram: float,
    disk: float,
    *,
    db: AsyncSession | None = None,
) -> Metric:
    """Сохраняет замер метрик и обновляет время последней связи агента."""
    if db is None:
        async with session() as own_db:
            return await add_metric(agent_id, cpu, ram, disk, db=own_db)

    metric = Metric(agent_id=agent_id, cpu=cpu, ram=ram, disk=disk)
    db.add(metric)
    agent = await db.get(Agent, agent_id)
    if agent is not None:
        agent.last_seen = utcnow()
    await db.flush()
    return metric


async def get_recent_metrics(agent_id: int, hours: int = 24, *, db: AsyncSession | None = None) -> list[Metric]:
    """Метрики агента за последние hours часов, от старых к новым."""
    if db is None:
        async with session() as own_db:
            return await get_recent_metrics(agent_id, hours, db=own_db)

    since = utcnow() - timedelta(hours=hours)
    query = (
        select(Metric)
        .where(Metric.agent_id == agent_id, Metric.ts >= since)
        .order_by(Metric.ts)
    )
    return list((await db.scalars(query)).all())


async def get_metrics_average(agent_id: int, hours: int = 24, *, db: AsyncSession | None = None) -> dict[str, float]:
    """Средние значения метрик за период. Пустой словарь, если данных нет."""
    if db is None:
        async with session() as own_db:
            return await get_metrics_average(agent_id, hours, db=own_db)

    since = utcnow() - timedelta(hours=hours)
    row = (
        await db.execute(
            select(
                func.avg(Metric.cpu),
                func.avg(Metric.ram),
                func.avg(Metric.disk),
                func.count(Metric.id),
            ).where(Metric.agent_id == agent_id, Metric.ts >= since)
        )
    ).one()
    cpu, ram, disk, count = row
    if not count:
        return {}
    return {"cpu": round(float(cpu), 1), "ram": round(float(ram), 1), "disk": round(float(disk), 1)}


async def get_last_metric(agent_id: int, *, db: AsyncSession | None = None) -> Metric | None:
    """Последний замер агента."""
    if db is None:
        async with session() as own_db:
            return await get_last_metric(agent_id, db=own_db)
    query = select(Metric).where(Metric.agent_id == agent_id).order_by(Metric.ts.desc()).limit(1)
    return await db.scalar(query)


async def purge_old_metrics(days: int | None = None, *, db: AsyncSession | None = None) -> int:
    """Удаляет метрики агентов и локального сервера старше срока хранения (30 дней)."""
    if db is None:
        async with session() as own_db:
            return await purge_old_metrics(days, db=own_db)

    days = days or get_settings().metrics_retention_days
    border = utcnow() - timedelta(days=days)
    r1 = await db.execute(delete(Metric).where(Metric.ts < border))
    r2 = await db.execute(delete(LocalMetric).where(LocalMetric.ts < border))
    return int((r1.rowcount or 0) + (r2.rowcount or 0))


async def add_local_metric(
    cpu: float,
    ram: float,
    disk: float,
    *,
    db: AsyncSession | None = None,
) -> LocalMetric:
    """Сохраняет минутный замер CPU, RAM и диска локального сервера."""
    if db is None:
        async with session() as own_db:
            return await add_local_metric(cpu, ram, disk, db=own_db)

    row = LocalMetric(cpu=cpu, ram=ram, disk=disk)
    db.add(row)
    await db.flush()
    return row


async def get_recent_local_metrics(hours: int = 24, *, db: AsyncSession | None = None) -> list[LocalMetric]:
    """История метрик локального сервера за последние hours часов."""
    if db is None:
        async with session() as own_db:
            return await get_recent_local_metrics(hours, db=own_db)

    since = utcnow() - timedelta(hours=hours)
    query = select(LocalMetric).where(LocalMetric.ts >= since).order_by(LocalMetric.ts)
    return list((await db.scalars(query)).all())


async def get_history_after(
    user_id: int,
    after_id: int,
    *,
    limit: int = 60,
    db: AsyncSession | None = None,
) -> list[Message]:
    """Сообщения пользователя с id > after_id (для живой синхронизации Telegram ↔ Web)."""
    if db is None:
        async with session() as own_db:
            return await get_history_after(user_id, after_id, limit=limit, db=own_db)

    query = (
        select(Message)
        .where(Message.user_id == user_id, Message.id > after_id)
        .order_by(Message.id)
        .limit(limit)
    )
    return list((await db.scalars(query)).all())


# ----------------------------------------------------------------- alerts
async def add_alert(
    rule: str,
    value: str = "",
    agent_id: int | None = None,
    *,
    db: AsyncSession | None = None,
) -> Alert:
    """Записывает предупреждение."""
    if db is None:
        async with session() as own_db:
            return await add_alert(rule, value, agent_id, db=own_db)

    alert = Alert(rule=rule, value=value, agent_id=agent_id)
    db.add(alert)
    await db.flush()
    return alert


async def get_last_alert(rule: str, agent_id: int | None = None, *, db: AsyncSession | None = None) -> Alert | None:
    """Последнее предупреждение по правилу — для антиспама (раздел 7.4)."""
    if db is None:
        async with session() as own_db:
            return await get_last_alert(rule, agent_id, db=own_db)

    query = select(Alert).where(Alert.rule == rule, Alert.agent_id.is_(None) if agent_id is None else Alert.agent_id == agent_id)
    query = query.order_by(Alert.ts.desc()).limit(1)
    return await db.scalar(query)


async def get_alerts(hours: int = 24, *, db: AsyncSession | None = None) -> list[Alert]:
    """История предупреждений за последние hours часов."""
    if db is None:
        async with session() as own_db:
            return await get_alerts(hours, db=own_db)

    since = utcnow() - timedelta(hours=hours)
    query = select(Alert).where(Alert.ts >= since).order_by(Alert.ts.desc())
    return list((await db.scalars(query)).all())


async def resolve_alert(alert_id: int, *, db: AsyncSession | None = None) -> Alert | None:
    """Отмечает предупреждение решённым, когда проблема ушла."""
    if db is None:
        async with session() as own_db:
            return await resolve_alert(alert_id, db=own_db)

    alert = await db.get(Alert, alert_id)
    if alert is not None and alert.resolved_at is None:
        alert.resolved_at = utcnow()
        await db.flush()
    return alert


# ------------------------------------------------------------- login codes
async def add_login_code(
    user_id: int,
    code_hash: str,
    expires_at: datetime,
    *,
    db: AsyncSession | None = None,
) -> LoginCode:
    """Сохраняет хэш одноразового кода входа."""
    if db is None:
        async with session() as own_db:
            return await add_login_code(user_id, code_hash, expires_at, db=own_db)

    code = LoginCode(user_id=user_id, code_hash=code_hash, expires_at=expires_at)
    db.add(code)
    await db.flush()
    return code


async def find_login_code(user_id: int, code_hash: str, *, db: AsyncSession | None = None) -> LoginCode | None:
    """Находит действующий код: совпадает хэш и срок ещё не истёк."""
    if db is None:
        async with session() as own_db:
            return await find_login_code(user_id, code_hash, db=own_db)

    query = select(LoginCode).where(
        LoginCode.user_id == user_id,
        LoginCode.code_hash == code_hash,
        LoginCode.expires_at > utcnow(),
    )
    return await db.scalar(query)


async def consume_login_code(code_hash: str, *, db: AsyncSession | None = None) -> LoginCode | None:
    """Находит действующий одноразовый код по хэшу и сразу удаляет его (вход по коду)."""
    if db is None:
        async with session() as own_db:
            return await consume_login_code(code_hash, db=own_db)

    query = select(LoginCode).where(
        LoginCode.code_hash == code_hash,
        LoginCode.expires_at > utcnow(),
    )
    row = await db.scalar(query)
    if row is None:
        return None
    await db.execute(delete(LoginCode).where(LoginCode.id == row.id))
    return row


async def delete_login_codes(user_id: int, *, db: AsyncSession | None = None) -> int:
    """Удаляет коды пользователя: после успешного входа или при выдаче нового."""
    if db is None:
        async with session() as own_db:
            return await delete_login_codes(user_id, db=own_db)

    result = await db.execute(delete(LoginCode).where(LoginCode.user_id == user_id))
    return int(result.rowcount or 0)


async def purge_expired_login_codes(*, db: AsyncSession | None = None) -> int:
    """Удаляет просроченные коды входа."""
    if db is None:
        async with session() as own_db:
            return await purge_expired_login_codes(db=own_db)

    result = await db.execute(delete(LoginCode).where(LoginCode.expires_at <= utcnow()))
    return int(result.rowcount or 0)


# ------------------------------------------------------------ app settings
async def get_setting(key: str, default: str | None = None, *, db: AsyncSession | None = None) -> str | None:
    """Читает сохранённую настройку по ключу."""
    if db is None:
        async with session() as own_db:
            return await get_setting(key, default, db=own_db)
    row = await db.get(AppSetting, key)
    return row.value if row is not None else default


async def set_setting(key: str, value: str, *, db: AsyncSession | None = None) -> AppSetting:
    """Сохраняет или обновляет настройку по ключу."""
    if db is None:
        async with session() as own_db:
            return await set_setting(key, value, db=own_db)
    row = await db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key, value=value)
        db.add(row)
    else:
        row.value = value
        row.updated_at = utcnow()
    await db.flush()
    return row


async def delete_setting(key: str, *, db: AsyncSession | None = None) -> bool:
    """Удаляет настройку по ключу. Возвращает True, если запись существовала."""
    if db is None:
        async with session() as own_db:
            return await delete_setting(key, db=own_db)
    result = await db.execute(delete(AppSetting).where(AppSetting.key == key))
    return bool(result.rowcount)
