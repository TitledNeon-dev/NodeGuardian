"""Правила автоматических предупреждений (алертов) без участия ИИ (раздел 7.4 плана).

Проверяются каждую минуту:
  1. CPU локального сервера выше 90 % дольше 5 минут;
  2. Диск локального сервера или удалённого агента заполнен больше чем на 90 %;
  3. Удалённый агент не выходил на связь дольше 3 минут;
  4. Наблюдаемый сайт не открылся 2 проверки подряд.

Антиспам: одно и то же предупреждение отправляется не чаще раза в 30 минут.
Когда проблема уходит, предупреждение помечается решённым и приходит уведомление
о восстановлении.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import psutil

from app.automation.notifier import notify_admins
from app.storage import db
from app.storage.models import utcnow

logger = logging.getLogger(__name__)


def _read_local_cpu_and_disk() -> tuple[float, float]:
    """Синхронное чтение CPU и диска локального сервера."""
    cpu = psutil.cpu_percent(interval=0.5)
    disk_root = Path.cwd().anchor or "/"
    disk = psutil.disk_usage(disk_root).percent
    return float(cpu), float(disk)


class AlertManager:
    """Менеджер правил алертов с антиспамом и отслеживанием восстановления."""

    def __init__(
        self,
        *,
        cpu_threshold: float = 90.0,
        cpu_recover: float = 80.0,
        cpu_duration_seconds: int = 300,
        disk_threshold: float = 90.0,
        disk_recover: float = 85.0,
        agent_offline_seconds: int = 180,
        site_fail_threshold: int = 2,
        cooldown_seconds: int = 1800,
    ):
        self.cpu_threshold = cpu_threshold
        self.cpu_recover = cpu_recover
        self.cpu_duration_seconds = cpu_duration_seconds
        self.disk_threshold = disk_threshold
        self.disk_recover = disk_recover
        self.agent_offline_seconds = agent_offline_seconds
        self.site_fail_threshold = site_fail_threshold
        self.cooldown_seconds = cooldown_seconds

        # Временная метка (UTC), когда CPU впервые превысил порог.
        self._cpu_high_since: datetime | None = None
        # Счётчик подряд идущих провалов проверки каждого сайта.
        self._site_failures: dict[str, int] = {}

    async def _fire(
        self,
        rule: str,
        value: str,
        message: str,
        *,
        agent_id: int | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Создаёт алерт с учётом антиспама (не чаще раза в cooldown_seconds)."""
        current = now or utcnow()
        last = await db.get_last_alert(rule, agent_id=agent_id)
        if last is not None and last.resolved_at is None:
            elapsed = (current - last.ts).total_seconds()
            if elapsed < self.cooldown_seconds:
                return False

        await db.add_alert(rule=rule, value=value, agent_id=agent_id)
        logger.warning("Алерт [%s] (agent_id=%s): %s", rule, agent_id, value)
        await notify_admins(f"🚨 <b>Предупреждение</b>\n{message}")
        return True

    async def _resolve(
        self,
        rule: str,
        recovery_message: str,
        *,
        agent_id: int | None = None,
    ) -> bool:
        """Закрывает активный алерт и присылает уведомление о восстановлении."""
        last = await db.get_last_alert(rule, agent_id=agent_id)
        if last is None or last.resolved_at is not None:
            return False

        await db.resolve_alert(last.id)
        logger.info("Восстановлено [%s] (agent_id=%s)", rule, agent_id)
        await notify_admins(f"✅ <b>Восстановлено</b>\n{recovery_message}")
        return True

    async def check_local_metrics(
        self,
        *,
        cpu: float | None = None,
        disk: float | None = None,
        now: datetime | None = None,
    ) -> list[str]:
        """Проверяет CPU (>90% дольше 5 мин) и диск (>90%) локального сервера."""
        events: list[str] = []
        current = now or utcnow()

        if cpu is None or disk is None:
            measured_cpu, measured_disk = await asyncio.to_thread(_read_local_cpu_and_disk)
            cpu = measured_cpu if cpu is None else cpu
            disk = measured_disk if disk is None else disk

        # --- CPU ---
        if cpu >= self.cpu_threshold:
            if self._cpu_high_since is None:
                self._cpu_high_since = current
            held_for = (current - self._cpu_high_since).total_seconds()
            if held_for >= self.cpu_duration_seconds:
                fired = await self._fire(
                    "cpu_high",
                    f"CPU {cpu:.1f}% ({int(held_for // 60)} мин)",
                    f"Высокая нагрузка CPU на сервере ассистента: <b>{cpu:.1f}%</b> "
                    f"(держится уже {max(1, int(held_for // 60))} мин).",
                    agent_id=None,
                    now=current,
                )
                if fired:
                    events.append("cpu_high:fired")
        elif cpu <= self.cpu_recover:
            self._cpu_high_since = None
            if await self._resolve(
                "cpu_high",
                f"Нагрузка CPU на сервере вернулась в норму: <b>{cpu:.1f}%</b>.",
                agent_id=None,
            ):
                events.append("cpu_high:resolved")

        # --- Диск ---
        if disk >= self.disk_threshold:
            if await self._fire(
                "disk_high",
                f"Диск {disk:.1f}%",
                f"Мало места на диске сервера ассистента: занято <b>{disk:.1f}%</b>.",
                agent_id=None,
                now=current,
            ):
                events.append("disk_high:fired")
        elif disk <= self.disk_recover:
            if await self._resolve(
                "disk_high",
                f"Заполнение диска сервера снизилось до <b>{disk:.1f}%</b>.",
                agent_id=None,
            ):
                events.append("disk_high:resolved")

        return events

    async def check_agents(self, *, now: datetime | None = None) -> list[str]:
        """Проверяет удалённых агентов: пропажа со связи (>3 мин) и заполнение диска (>90%)."""
        events: list[str] = []
        current = now or utcnow()
        agents = await db.list_agents()

        for agent in agents:
            if agent.last_seen is None:
                continue

            silent_for = (current - agent.last_seen).total_seconds()
            if silent_for > self.agent_offline_seconds:
                mins = int(silent_for // 60)
                if await self._fire(
                    "agent_offline",
                    f"Агент «{agent.name}» молчит {mins} мин",
                    f"Удалённый компьютер <b>{agent.name}</b> не выходит на связь уже {mins} мин.",
                    agent_id=agent.id,
                    now=current,
                ):
                    events.append(f"agent_offline:{agent.name}:fired")
            else:
                if await self._resolve(
                    "agent_offline",
                    f"Удалённый компьютер <b>{agent.name}</b> снова на связи.",
                    agent_id=agent.id,
                ):
                    events.append(f"agent_offline:{agent.name}:resolved")

            # Проверка диска удалённого агента по последнему замеру.
            last_metric = await db.get_last_metric(agent.id)
            if last_metric is not None:
                if last_metric.disk >= self.disk_threshold:
                    if await self._fire(
                        "disk_high",
                        f"Диск «{agent.name}» {last_metric.disk:.1f}%",
                        f"Мало места на диске <b>{agent.name}</b>: занято <b>{last_metric.disk:.1f}%</b>.",
                        agent_id=agent.id,
                        now=current,
                    ):
                        events.append(f"disk_high:{agent.name}:fired")
                elif last_metric.disk <= self.disk_recover:
                    if await self._resolve(
                        "disk_high",
                        f"Заполнение диска <b>{agent.name}</b> снизилось до <b>{last_metric.disk:.1f}%</b>.",
                        agent_id=agent.id,
                    ):
                        events.append(f"disk_high:{agent.name}:resolved")

        return events

    async def check_websites(
        self,
        urls: list[str] | None = None,
        *,
        now: datetime | None = None,
    ) -> list[str]:
        """Проверяет отслеживаемые сайты; алерт при 2 сбоях подряд."""
        events: list[str] = []
        current = now or utcnow()

        if urls is None:
            tasks = await db.get_active_tasks()
            urls = [
                str(task.payload["url"])
                for task in tasks
                if task.kind == "watch_site" and task.payload.get("url")
            ]

        if not urls:
            return events

        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as http:
            for url in urls:
                ok = False
                detail = "недоступен"
                try:
                    resp = await http.get(url)
                    ok = resp.status_code < 400
                    detail = f"HTTP {resp.status_code}"
                except httpx.HTTPError as error:
                    detail = str(error)

                rule_name = f"site_down:{url}"
                if ok:
                    self._site_failures[url] = 0
                    if await self._resolve(
                        rule_name,
                        f"Сайт <b>{url}</b> снова открывается ({detail}).",
                    ):
                        events.append(f"{rule_name}:resolved")
                else:
                    fails = self._site_failures.get(url, 0) + 1
                    self._site_failures[url] = fails
                    if fails >= self.site_fail_threshold:
                        if await self._fire(
                            rule_name,
                            f"{url}: {detail}",
                            f"Сайт <b>{url}</b> не открывается ({fails} проверки подряд): {detail}.",
                            now=current,
                        ):
                            events.append(f"{rule_name}:fired")

        return events

    async def check_all(self) -> list[str]:
        """Выполняет полный цикл проверки всех правил алертов."""
        events: list[str] = []
        events.extend(await self.check_local_metrics())
        events.extend(await self.check_agents())
        events.extend(await self.check_websites())
        return events


# Единый экземпляр для планировщика.
alert_manager = AlertManager()
