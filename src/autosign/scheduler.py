import asyncio
import logging
import random
from datetime import datetime, time, timedelta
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

DEFAULT_QUIET_PERIOD = {"enabled": True, "start": "00:30", "end": "08:30"}


class DailyScheduler:
    def __init__(self, config: dict[str, Any], db: Database, tg: TelegramUserClient):
        self.config = config
        self.db = db
        self.tg = tg
        self.timezone = ZoneInfo(config.get("timezone", "Asia/Shanghai"))
        self.default_wait = int(config.get("default_wait_seconds_after_command", 8))
        self.poll_seconds = int(config.get("poll_seconds", 20))
        self.fixed_gap_minutes = int(config.get("fixed_message_gap_minutes", 3))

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
                self._schedule_initial_run(task, now)
                continue

            due_key = self._due_key(task, now)
            if due_key is None or self.db.has_run(task["id"], due_key):
                continue

            schedule = self._schedule(task)
            chat = self._select_chat(task, schedule)
            chat_key = self._chat_key(chat)

            if schedule["type"] == "fixed" and self._should_delay_fixed(task, now, due_key):
                delayed_at = now + timedelta(minutes=self.fixed_gap_minutes)
                self.db.set_next_run_at(task["id"], delayed_at.isoformat())
                logger.info("Fixed task delayed once: %s -> %s", task["id"], delayed_at.isoformat())
                continue

            if schedule["type"] != "fixed" and self._should_delay_after_recent_message(chat_key, now):
                delayed_at = now + timedelta(minutes=self.fixed_gap_minutes)
                self.db.set_next_run_at(task["id"], delayed_at.isoformat())
                logger.info("Interval task delayed by recent same-chat message: %s -> %s", task["id"], delayed_at.isoformat())
                continue

            run_id = self.db.start_run(task["id"], due_key, self._schedule_label(task))
            if run_id is None:
                continue

            if schedule["type"] != "fixed" and self._is_quiet_time(task, now):
                self.db.finish_run(run_id, "skipped", "Skipped by quiet_period")
                logger.info("Task skipped by quiet_period: %s", task["id"])
                self._schedule_next_if_needed(task, now)
                continue

            await self._execute_task(run_id, task, due_key, chat, chat_key, now)
            self._schedule_next_if_needed(task, now)

    def _due_key(self, task: dict[str, Any], now: datetime) -> str | None:
        schedule = self._schedule(task)
        schedule_type = schedule["type"]

        if schedule_type == "fixed":
            delayed_at = self._fixed_delayed_at(task, now)
            if delayed_at:
                if now >= delayed_at:
                    return f"{now.date().isoformat()}#delayed"
                return None

            hour, minute = [int(part) for part in schedule["at"].split(":")]
            scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if scheduled <= now < scheduled + timedelta(minutes=2):
                return now.date().isoformat()
            return None

        next_run_at = self.db.get_next_run_at(task["id"])
        if not next_run_at:
            return None

        due_at = self._parse_datetime(next_run_at)
        if due_at is None:
            logger.warning("Invalid next_run_at for task %s, running now", task["id"])
            return self._interval_due_key(now)

        if now >= due_at:
            return self._interval_due_key(now)
        return None

    def _fixed_delayed_at(self, task: dict[str, Any], now: datetime) -> datetime | None:
        next_run_at = self.db.get_next_run_at(task["id"])
        if not next_run_at:
            return None
        delayed_at = self._parse_datetime(next_run_at)
        if delayed_at is None:
            self.db.clear_next_run_at(task["id"])
            return None
        if delayed_at.date() != now.date():
            self.db.clear_next_run_at(task["id"])
            return None
        return delayed_at

    def _parse_datetime(self, value: str) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=self.timezone)
        return parsed.astimezone(self.timezone)

    def _needs_initial_schedule(self, task: dict[str, Any]) -> bool:
        schedule = self._schedule(task)
        return schedule["type"] != "fixed" and not self.db.get_next_run_at(task["id"])

    def _schedule_initial_run(self, task: dict[str, Any], now: datetime) -> None:
        schedule = self._schedule(task)
        value = self._interval_value(schedule)
        unit = schedule["unit"]
        base_at = self._initial_base_at(schedule, now)
        next_run_at = base_at + timedelta(seconds=value * UNIT_SECONDS[unit])
        self.db.set_next_run_at(task["id"], next_run_at.isoformat(), value, unit)
        logger.info(
            "Initial run scheduled: %s at %s (base=%s, +%s%s)",
            task["id"],
            next_run_at.strftime("%Y-%m-%d %H:%M:%S %Z"),
            base_at.strftime("%Y-%m-%d %H:%M:%S %Z"),
            value,
            unit,
        )

    def _initial_base_at(self, schedule: dict[str, Any], now: datetime) -> datetime:
        start_at = schedule.get("start_at")
        if not start_at:
            return now
        start_time = self._parse_hhmm(start_at)
        base_at = now.replace(
            hour=start_time.hour,
            minute=start_time.minute,
            second=0,
            microsecond=0,
        )
        if base_at <= now:
            base_at += timedelta(days=1)
        return base_at

    def _schedule_next_if_needed(self, task: dict[str, Any], now: datetime) -> None:
        schedule = self._schedule(task)
        if schedule["type"] == "fixed":
            self.db.clear_next_run_at(task["id"])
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

    def _should_delay_fixed(self, task: dict[str, Any], now: datetime, due_key: str) -> bool:
        if self.fixed_gap_minutes <= 0 or due_key.endswith("#delayed"):
            return False
        chat_key = self._chat_key(self._select_chat(task, self._schedule(task)))
        start_at = (now - timedelta(minutes=self.fixed_gap_minutes)).isoformat()
        end_at = (now + timedelta(minutes=self.fixed_gap_minutes)).isoformat()
        return self.db.has_chat_message_between(chat_key, start_at, end_at)

    def _should_delay_after_recent_message(self, chat_key: str, now: datetime) -> bool:
        if self.fixed_gap_minutes <= 0:
            return False
        start_at = (now - timedelta(minutes=self.fixed_gap_minutes)).isoformat()
        return self.db.has_chat_message_between(chat_key, start_at, now.isoformat())

    def _is_quiet_time(self, task: dict[str, Any], now: datetime) -> bool:
        period = task.get("quiet_period", self.config.get("quiet_period", DEFAULT_QUIET_PERIOD))
        if period is None:
            period = DEFAULT_QUIET_PERIOD
        if period.get("enabled", True) is False:
            return False
        start = self._parse_hhmm(period.get("start", DEFAULT_QUIET_PERIOD["start"]))
        end = self._parse_hhmm(period.get("end", DEFAULT_QUIET_PERIOD["end"]))
        current = now.time().replace(second=0, microsecond=0)
        if start <= end:
            return start <= current < end
        return current >= start or current < end

    def _parse_hhmm(self, value: str) -> time:
        hour, minute = [int(part) for part in str(value).split(":")]
        return time(hour=hour, minute=minute)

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
            start = f" from {schedule['start_at']}" if schedule.get("start_at") else ""
            return f"every {schedule['every']}{schedule['unit']}{start}"
        values = ",".join(str(item) for item in schedule["values"])
        start = f" from {schedule['start_at']}" if schedule.get("start_at") else ""
        return f"random [{values}]{schedule['unit']}{start}"

    def _task_chats(self, task: dict[str, Any]) -> list[Any]:
        raw = task["chat"]
        if isinstance(raw, list):
            return raw
        return [raw]

    def _select_chat(self, task: dict[str, Any], schedule: dict[str, Any]) -> str | int:
        chats = self._task_chats(task)
        if len(chats) == 1 or schedule["type"] == "fixed":
            return normalize_chat(chats[0])
        index = self.db.get_chat_index(task["id"], len(chats))
        return normalize_chat(chats[index])

    def _advance_chat_if_needed(self, task: dict[str, Any], schedule: dict[str, Any]) -> None:
        chats = self._task_chats(task)
        if len(chats) > 1 and schedule["type"] != "fixed":
            self.db.advance_chat_index(task["id"], len(chats))

    def _chat_key(self, chat: str | int) -> str:
        return str(chat)

    async def _execute_task(
        self,
        run_id: int,
        task: dict[str, Any],
        due_key: str,
        chat: str | int,
        chat_key: str,
        started_at: datetime,
    ) -> None:
        name = task.get("name") or task["id"]
        logger.info("Executing task: %s [%s]", name, due_key)

        try:
            message_sent = False
            for index, action in enumerate(task["actions"], start=1):
                action_type = action["type"]
                if action_type == "checkin":
                    await self._run_checkin(run_id, index, chat, action)
                elif action_type == "message":
                    await self._run_message(run_id, index, task["id"], chat, action)
                    message_sent = True
                else:
                    raise ValueError(f"Unknown action type: {action_type}")

            if message_sent:
                self.db.add_chat_message_event(task["id"], chat_key, started_at.isoformat())
                self._advance_chat_if_needed(task, self._schedule(task))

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
