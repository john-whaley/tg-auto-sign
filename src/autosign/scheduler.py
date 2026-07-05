import asyncio
import logging
import random
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .db import Database
from .telegram_client import TelegramUserClient, normalize_chat

logger = logging.getLogger(__name__)

UNIT_SECONDS = {
    "s": 1,
    "m": 60,
    "h": 60 * 60,
    "d": 24 * 60 * 60,
}


class DailyScheduler:
    def __init__(self, config: dict[str, Any], db: Database, tg: TelegramUserClient):
        self.config = config
        self.db = db
        self.tg = tg
        self.timezone = ZoneInfo(config.get("timezone", "Asia/Shanghai"))
        self.default_wait = int(config.get("default_wait_seconds_after_command", 8))
        self.poll_seconds = int(config.get("poll_seconds", 20))

    async def run_forever(self) -> None:
        logger.info("Scheduler started, timezone: %s", self.timezone.key)
        self._log_next_tasks()
        while True:
            await self.run_due_tasks()
            await asyncio.sleep(self.poll_seconds)

    async def run_due_tasks(self) -> None:
        now = datetime.now(self.timezone)
        for task in self.config["tasks"]:
            if not task.get("enabled", True):
                continue

            if self._needs_initial_schedule(task):
                self._schedule_next_if_needed(task, now)
                continue

            due_key = self._due_key(task, now)
            if due_key is None or self.db.has_run(task["id"], due_key):
                continue

            run_id = self.db.start_run(task["id"], due_key, self._schedule_label(task))
            if run_id is None:
                continue

            await self._execute_task(run_id, task, due_key)
            self._schedule_next_if_needed(task, now)

    def _due_key(self, task: dict[str, Any], now: datetime) -> str | None:
        schedule = self._schedule(task)
        schedule_type = schedule["type"]

        if schedule_type == "fixed":
            hour, minute = [int(part) for part in schedule["at"].split(":")]
            scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if scheduled <= now < scheduled + timedelta(minutes=2):
                return now.date().isoformat()
            return None

        next_run_at = self.db.get_next_run_at(task["id"])
        if not next_run_at:
            return None

        try:
            due_at = datetime.fromisoformat(next_run_at)
        except ValueError:
            logger.warning("Invalid next_run_at for task %s, running now", task["id"])
            return self._interval_due_key(now)

        if due_at.tzinfo is None:
            due_at = due_at.replace(tzinfo=self.timezone)
        else:
            due_at = due_at.astimezone(self.timezone)

        if now >= due_at:
            return self._interval_due_key(now)
        return None

    def _needs_initial_schedule(self, task: dict[str, Any]) -> bool:
        schedule = self._schedule(task)
        return schedule["type"] != "fixed" and not self.db.get_next_run_at(task["id"])

    def _schedule_next_if_needed(self, task: dict[str, Any], now: datetime) -> None:
        schedule = self._schedule(task)
        if schedule["type"] == "fixed":
            return

        value = self._interval_value(schedule)
        unit = schedule["unit"]
        next_run_at = now + timedelta(seconds=value * UNIT_SECONDS[unit])
        self.db.set_next_run_at(task["id"], next_run_at.isoformat(), value, unit)
        logger.info(
            "Next run scheduled: %s at %s (+%s%s)",
            task["id"],
            next_run_at.strftime("%Y-%m-%d %H:%M:%S %Z"),
            value,
            unit,
        )

    def _schedule(self, task: dict[str, Any]) -> dict[str, Any]:
        raw = task["time"]
        if isinstance(raw, str):
            return {"type": "fixed", "at": raw}
        if raw.get("type", "fixed") == "fixed":
            return {"type": "fixed", "at": raw["at"]}
        return raw

    def _interval_value(self, schedule: dict[str, Any]) -> int:
        if schedule["type"] == "interval":
            return int(schedule["every"])
        return int(random.choice(schedule["values"]))

    def _interval_due_key(self, now: datetime) -> str:
        return now.replace(microsecond=0).isoformat()

    def _schedule_label(self, task: dict[str, Any]) -> str:
        schedule = self._schedule(task)
        if schedule["type"] == "fixed":
            return schedule["at"]
        if schedule["type"] == "interval":
            return f"every {schedule['every']}{schedule['unit']}"
        values = ",".join(str(item) for item in schedule["values"])
        return f"random [{values}]{schedule['unit']}"

    async def _execute_task(self, run_id: int, task: dict[str, Any], due_key: str) -> None:
        name = task.get("name") or task["id"]
        chat = normalize_chat(task["chat"])
        logger.info("Executing task: %s [%s]", name, due_key)

        try:
            for index, action in enumerate(task["actions"], start=1):
                action_type = action["type"]
                if action_type == "checkin":
                    await self._run_checkin(run_id, index, chat, action)
                elif action_type == "message":
                    await self._run_message(run_id, index, task["id"], chat, action)
                else:
                    raise ValueError(f"Unknown action type: {action_type}")

            self.db.finish_run(run_id, "success", "Task completed")
            logger.info("Task completed: %s", name)
        except Exception as exc:
            logger.exception("Task failed: %s", name)
            self.db.finish_run(run_id, "failed", str(exc))

    async def _run_checkin(self, run_id: int, index: int, chat: str | int, action: dict[str, Any]) -> None:
        text = str(action["text"]).strip()
        wait_seconds = int(action.get("wait_seconds", self.default_wait))
        response = await self.tg.send_checkin(chat, text, wait_seconds)
        keywords = [str(k) for k in action.get("success_keywords", []) if str(k).strip()]

        if keywords and not any(keyword in response for keyword in keywords):
            self.db.log_action(run_id, index, "checkin", "failed", text, response)
            raise RuntimeError(f"Checkin response did not match success_keywords: {response or 'no response'}")

        self.db.log_action(run_id, index, "checkin", "success", text, response)
        logger.info("Checkin action completed, response: %s", response[:200] if response else "no response")

    async def _run_message(self, run_id: int, index: int, task_id: str, chat: str | int, action: dict[str, Any]) -> None:
        texts = [str(t).strip() for t in action["texts"] if str(t).strip()]
        mode = action.get("mode", "fixed")

        if mode == "random":
            text = random.choice(texts)
        elif mode == "rotate":
            text = texts[self.db.next_message_index(task_id, len(texts))]
        else:
            text = texts[0]

        response = await self.tg.send_text(chat, text)
        self.db.log_action(run_id, index, "message", "success", text, response)
        logger.info("Message action completed: %s", text[:80])

    def _log_next_tasks(self) -> None:
        enabled = [t for t in self.config["tasks"] if t.get("enabled", True)]
        for task in sorted(enabled, key=lambda item: self._schedule_label(item)):
            logger.info("Enabled: %s %s -> %s", self._schedule_label(task), task.get("name", task["id"]), task["chat"])
