"""Модели базы данных SQLite (раздел 8.1 плана).

Все отметки времени хранятся в UTC без часового пояса — так их проще
сравнивать в запросах. Перевод в местное время делается при выводе
(часовой пояс задаётся настройкой TIMEZONE).

История диалога только дополняется: сообщения не редактируются и не удаляются
(раздел 5.3 плана).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Текущее время в UTC без часового пояса."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    """Базовый класс всех моделей."""


class User(Base):
    """Пользователь с доступом к ассистенту."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Message(Base):
    """Сообщение диалога: текст пользователя или ответ ассистента."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(16))
    role: Mapped[str] = mapped_column(String(16))
    # Строка для сообщения пользователя; список блоков ответа для ассистента (раздел 5.4).
    content_json: Mapped[Any] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    def to_api(self) -> dict[str, Any]:
        """Представление сообщения для запроса в Claude API."""
        return {"role": self.role, "content": self.content_json}


class Task(Base):
    """Напоминание или задача по расписанию (раздел 8.1 плана)."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    # Расписание: {"time": "08:00", "days": [...]} или {"at": "2026-12-16T20:00"}.
    schedule: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Содержание задачи: например {"text": "сделать бэкап"} или {"report": "daily"}.
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Agent(Base):
    """Удалённый компьютер, который присылает метрики (раздел 7.5 плана)."""

    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    # В базе хранится только хэш токена, сам токен — в окружении агента.
    token_hash: Mapped[str] = mapped_column(String(128))
    last_seen: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Metric(Base):
    """Замер метрик удалённого компьютера."""

    __tablename__ = "metrics"
    __table_args__ = (Index("ix_metrics_agent_ts", "agent_id", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    cpu: Mapped[float] = mapped_column(Float)
    ram: Mapped[float] = mapped_column(Float)
    disk: Mapped[float] = mapped_column(Float)


class LocalMetric(Base):
    """Исторический замер метрик локального сервера ассистента (раз в минуту)."""

    __tablename__ = "local_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    cpu: Mapped[float] = mapped_column(Float)
    ram: Mapped[float] = mapped_column(Float)
    disk: Mapped[float] = mapped_column(Float)


class Alert(Base):
    """Предупреждение и его статус (раздел 7.4 плана)."""

    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_agent_rule_ts", "agent_id", "rule", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # None — предупреждение о самом сервере ассистента, а не об удалённом агенте.
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    rule: Mapped[str] = mapped_column(String(64))
    value: Mapped[str] = mapped_column(String(200), default="")
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)


class LoginCode(Base):
    """Одноразовый код входа в веб-интерфейс (раздел 7.3 плана)."""

    __tablename__ = "login_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Хранится только хэш кода, сам код известен лишь пользователю.
    code_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AppSetting(Base):
    """Сохраняемые настройки приложения (например, выбранная модель LLM)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
