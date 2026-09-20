import asyncio
import logging
import random
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .db import Database
from .telegram_client import TelegramUserClient, normalize_chat
from .text_source import RemoteTextSourceError, lease_remote_texts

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

            schedule = self._schedule(task)
            if schedule["type"] == "quota_random":
                self._ensure_quota_schedule(task, now)
            elif schedule["type"] == "growth_quota_random":
                self._ensure_growth_schedule(task, now)

            if self._needs_initial_schedule(task):
                self._schedule_initial_run(task, now)
                continue

            due_key = self._due_key(task, now)
            if due_key is None or self.db.has_run(task["id"], due_key):
                continue

            chat = self._select_chat(task, schedule)
            chat_key = self._chat_key(chat)

            if schedule["type"] == "fixed" and self._should_delay_fixed(task, now, due_key):
                delayed_at = now + timedelta(minutes=self.fixed_gap_minutes)
                self.db.set_next_run_at(task["id"], delayed_at.isoformat())
                logger.info("Fixed task delayed once: %s -> %s", task["id"], delayed_at.isoformat())
                continue

            if schedule["type"] != "fixed" and self._should_delay_after_recent_message(chat_key, now):
                delayed_at = now + timedelta(minutes=self.fixed_gap_minutes)
                if schedule["type"] == "quota_random":
                    state = self.db.get_quota_state(task["id"])
                    if state:
                        self.db.update_quota_planned_time(
                            task["id"], int(state["current_index"]), delayed_at.isoformat()
                        )
                elif schedule["type"] == "growth_quota_random":
                    state = self.db.get_growth_state(task["id"])
                    if state:
                        self.db.update_growth_planned_time(
                            task["id"], int(state["current_index"]), delayed_at.isoformat()
                        )
                else:
                    self.db.set_next_run_at(task["id"], delayed_at.isoformat())
                logger.info("Task delayed by recent same-chat message: %s -> %s", task["id"], delayed_at.isoformat())
                continue

            run_id = self.db.start_run(task["id"], due_key, self._schedule_label(task))
            if run_id is None:
                continue

            if schedule["type"] != "fixed" and self._is_quiet_time(task, now):
                self.db.finish_run(run_id, "skipped", "Skipped by quiet_period")
                logger.info("Task skipped by quiet_period: %s", task["id"])
                self._advance_quota_if_needed(task, schedule)
                self._advance_growth_if_needed(task, schedule)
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

        if schedule_type == "quota_random":
            state = self.db.get_quota_state(task["id"])
            if not state:
                return None
            index = int(state["current_index"])
            planned = state["planned_times"]
            if index >= len(planned):
                return None
            due_at = self._parse_datetime(planned[index])
            if due_at and now >= due_at:
                return f"{state['period_start_at']}#{index}"
            return None

        if schedule_type == "growth_quota_random":
            state = self.db.get_growth_state(task["id"])
            if not state:
                return None
            index = int(state["current_index"])
            planned = state["planned_times"]
            if index >= len(planned):
                return None
            due_at = self._parse_datetime(planned[index])
            if due_at and now >= due_at:
                return f"{state['current_date']}#{index}"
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
        return schedule["type"] not in {"fixed", "quota_random", "growth_quota_random"} and not self.db.get_next_run_at(task["id"])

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
        if schedule["type"] == "quota_random":
            self._reset_quota_if_complete(task, now)
            return
        if schedule["type"] == "growth_quota_random":
            self._reset_growth_if_complete(task, now)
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

    def _ensure_quota_schedule(self, task: dict[str, Any], now: datetime) -> None:
        state = self.db.get_quota_state(task["id"])
        schedule = self._schedule(task)
        period_seconds = self._duration_seconds(schedule.get("period", "24h"))
        count = int(schedule.get("count", 1))
        if state:
            period_end = self._parse_datetime(state["period_end_at"])
            if period_end and now < period_end and int(state["current_index"]) < int(state["count"]):
                return
            start_at = period_end if period_end and period_end > now else now
        else:
            start_at = now
        self._create_quota_period(task, start_at, period_seconds, count)

    def _reset_quota_if_complete(self, task: dict[str, Any], now: datetime) -> None:
        state = self.db.get_quota_state(task["id"])
        if not state:
            return
        current_index = int(state["current_index"])
        period_end = self._parse_datetime(state["period_end_at"])
        if current_index < int(state["count"]) and period_end and now < period_end:
            return
        schedule = self._schedule(task)
        start_at = period_end if period_end and period_end > now else now
        self._create_quota_period(
            task,
            start_at,
            self._duration_seconds(schedule.get("period", "24h")),
            int(schedule.get("count", 1)),
        )

    def _create_quota_period(
        self,
        task: dict[str, Any],
        start_at: datetime,
        period_seconds: int,
        count: int,
    ) -> None:
        end_at = start_at + timedelta(seconds=period_seconds)
        schedule = self._schedule(task)
        min_gap_seconds = int(schedule.get("min_gap_minutes", 8)) * 60
        planned = self._generate_quota_times(task, start_at, end_at, count, min_gap_seconds)
        effective_count = len(planned)
        self.db.set_quota_state(
            task["id"],
            start_at.isoformat(),
            end_at.isoformat(),
            period_seconds,
            effective_count,
            0,
            [item.isoformat() for item in planned],
        )
        logger.info(
            "Quota period scheduled: %s start=%s end=%s count=%s requested_count=%s",
            task["id"],
            start_at.strftime("%Y-%m-%d %H:%M:%S %Z"),
            end_at.strftime("%Y-%m-%d %H:%M:%S %Z"),
            effective_count,
            count,
        )
        self._log_quota_plan(task, start_at, planned)

    def _generate_quota_times(
        self,
        task: dict[str, Any],
        start_at: datetime,
        end_at: datetime,
        count: int,
        min_gap_seconds: int,
    ) -> list[datetime]:
        period_seconds = max(int((end_at - start_at).total_seconds()), 1)
        max_count = (period_seconds // max(min_gap_seconds, 1)) + 1 if min_gap_seconds else count
        if min_gap_seconds and count > max_count:
            logger.warning(
                "Task %s count=%s is too dense for min_gap=%ss in period=%ss; using max feasible count=%s",
                task["id"],
                count,
                min_gap_seconds,
                period_seconds,
                max_count,
            )
            count = max_count

        offsets: list[int] = []
        attempts = 0
        while len(offsets) < count and attempts < count * 500:
            attempts += 1
            candidate = self._weighted_quota_offset(task, start_at, period_seconds)
            if all(abs(candidate - existing) >= min_gap_seconds for existing in offsets):
                offsets.append(candidate)

        while len(offsets) < count:
            candidate = random.randrange(0, period_seconds + 1)
            if all(abs(candidate - existing) >= min_gap_seconds for existing in offsets):
                offsets.append(candidate)
            elif min_gap_seconds == 0:
                offsets.append(candidate)

        offsets.sort()
        return [start_at + timedelta(seconds=offset) for offset in offsets]

    def _log_quota_plan(self, task: dict[str, Any], start_at: datetime, planned: list[datetime]) -> None:
        if not planned:
            logger.warning("Quota plan is empty: %s", task["id"])
            return

        lines = []
        previous = start_at
        for index, planned_at in enumerate(planned, start=1):
            gap_seconds = max(int((planned_at - previous).total_seconds()), 0)
            quiet_mark = " quiet" if self._is_quiet_time(task, planned_at) else ""
            item = "#{:02d} {} (+{}){}".format(
                index,
                planned_at.strftime("%Y-%m-%d %H:%M:%S %Z"),
                self._format_duration(gap_seconds),
                quiet_mark,
            )
            lines.append(item)
            previous = planned_at

        logger.info("Quota plan for %s:\n%s", task["id"], "\n".join(lines))

    def _weighted_quota_offset(self, task: dict[str, Any], start_at: datetime, period_seconds: int) -> int:
        for _ in range(200):
            candidate = random.randrange(0, period_seconds + 1)
            candidate_time = start_at + timedelta(seconds=candidate)
            if not self._is_quiet_time(task, candidate_time):
                return candidate
            if random.randrange(50) == 0:
                return candidate
        return random.randrange(0, period_seconds + 1)

    def _duration_seconds(self, value: str) -> int:
        text = str(value).strip().lower() or "24h"
        unit = text[-1]
        amount = int(text[:-1])
        return amount * UNIT_SECONDS[unit]

    def _format_duration(self, seconds: int) -> str:
        seconds = max(int(seconds), 0)
        days, remainder = divmod(seconds, UNIT_SECONDS["d"])
        hours, remainder = divmod(remainder, UNIT_SECONDS["h"])
        minutes, seconds = divmod(remainder, UNIT_SECONDS["m"])
        parts = []
        if days:
            parts.append(f"{days}d")
        if hours:
            parts.append(f"{hours}h")
        if minutes:
            parts.append(f"{minutes}m")
        if seconds or not parts:
            parts.append(f"{seconds}s")
        return "".join(parts)

    def _advance_quota_if_needed(self, task: dict[str, Any], schedule: dict[str, Any]) -> None:
        if schedule["type"] != "quota_random":
            return
        state = self.db.get_quota_state(task["id"])
        if not state:
            return
        self.db.advance_quota_index(task["id"], int(state["current_index"]) + 1)

    def _ensure_growth_schedule(self, task: dict[str, Any], now: datetime) -> None:
        state = self.db.get_growth_state(task["id"])
        schedule = self._schedule(task)
        if not state or self._growth_config_changed(state, schedule):
            self._create_growth_plan(task, now)
            return
        self._ensure_growth_day(task, now, state)

    def _growth_config_changed(self, state: dict[str, Any], schedule: dict[str, Any]) -> bool:
        expected_days = max(int(schedule.get("days", 30)), len(self._growth_counts(int(schedule["max_count"]))))
        return (
            int(state["max_count"]) != int(schedule["max_count"])
            or int(state["min_gap_minutes"]) != int(schedule.get("min_gap_minutes", 8))
            or int(state["effective_days"]) != expected_days
        )

    def _create_growth_plan(self, task: dict[str, Any], now: datetime) -> None:
        schedule = self._schedule(task)
        requested_days = int(schedule.get("days", 30))
        max_count = int(schedule["max_count"])
        min_gap_minutes = int(schedule.get("min_gap_minutes", 8))
        counts = self._growth_counts(max_count)
        effective_days = max(requested_days, len(counts))
        plan = self._growth_plan(now.date(), effective_days, counts)
        current_count = self._growth_count_for_date(plan, now.date(), max_count)
        planned = self._create_growth_day_times(task, now, current_count, min_gap_minutes)
        effective_count = len(planned)
        self.db.set_growth_state(
            task["id"],
            now.date().isoformat(),
            effective_days,
            max_count,
            min_gap_minutes,
            plan,
            now.date().isoformat(),
            effective_count,
            0,
            [item.isoformat() for item in planned],
        )
        logger.info(
            "Growth plan scheduled: %s start=%s requested_days=%s effective_days=%s max_count=%s",
            task["id"],
            now.date().isoformat(),
            requested_days,
            effective_days,
            max_count,
        )
        self._log_growth_plan(task["id"], plan, max_count)
        self._log_growth_day(task["id"], now.date().isoformat(), current_count, planned)

    def _ensure_growth_day(self, task: dict[str, Any], now: datetime, state: dict[str, Any]) -> None:
        today = now.date().isoformat()
        if state["current_date"] == today:
            return
        max_count = int(state["max_count"])
        min_gap_minutes = int(state["min_gap_minutes"])
        current_count = self._growth_count_for_date(state["growth_plan"], now.date(), max_count)
        planned = self._create_growth_day_times(task, now, current_count, min_gap_minutes)
        effective_count = len(planned)
        self.db.set_growth_state(
            task["id"],
            state["plan_start_date"],
            int(state["effective_days"]),
            max_count,
            min_gap_minutes,
            state["growth_plan"],
            today,
            effective_count,
            0,
            [item.isoformat() for item in planned],
        )
        self._log_growth_day(task["id"], today, current_count, planned)

    def _reset_growth_if_complete(self, task: dict[str, Any], now: datetime) -> None:
        state = self.db.get_growth_state(task["id"])
        if not state:
            return
        if int(state["current_index"]) < int(state["current_count"]):
            return
        self._ensure_growth_day(task, now, state)

    def _create_growth_day_times(
        self,
        task: dict[str, Any],
        now: datetime,
        count: int,
        min_gap_minutes: int,
    ) -> list[datetime]:
        if count <= 0:
            return []
        start_at = now if now.time() != time(0, 0) else now.replace(hour=0, minute=0, second=0, microsecond=0)
        end_at = now.replace(hour=23, minute=59, second=59, microsecond=0)
        if start_at >= end_at:
            return []
        return self._generate_quota_times(task, start_at, end_at, count, min_gap_minutes * 60)

    def _growth_counts(self, max_count: int) -> list[int]:
        counts = [1]
        for value in range(2, max_count + 1):
            if self._is_prime(value):
                counts.append(value)
        if counts[-1] != max_count:
            counts.append(max_count)
        return sorted(set(counts))

    def _is_prime(self, value: int) -> bool:
        if value < 2:
            return False
        for factor in range(2, int(value ** 0.5) + 1):
            if value % factor == 0:
                return False
        return True

    def _growth_plan(self, start_date, effective_days: int, counts: list[int]) -> list[dict[str, Any]]:
        if len(counts) == 1:
            day_offsets = [0]
        elif effective_days == len(counts):
            day_offsets = list(range(len(counts)))
        else:
            middle = sorted(random.sample(range(1, effective_days - 1), len(counts) - 2))
            day_offsets = [0, *middle, effective_days - 1]
        return [
            {
                "date": (start_date + timedelta(days=offset)).isoformat(),
                "count": count,
            }
            for offset, count in zip(day_offsets, counts)
        ]

    def _growth_count_for_date(self, plan: list[dict[str, Any]], current_date, max_count: int) -> int:
        current = current_date.isoformat()
        if current > plan[-1]["date"]:
            return max_count
        for item in plan:
            if item["date"] == current:
                return int(item["count"])
        return 0

    def _log_growth_plan(self, task_id: str, plan: list[dict[str, Any]], max_count: int) -> None:
        lines = [f"#{index:02d} {item['date']} count={item['count']}" for index, item in enumerate(plan, start=1)]
        logger.info(
            "Growth plan for %s:\n%s\nafter %s count=%s every day",
            task_id,
            "\n".join(lines),
            plan[-1]["date"],
            max_count,
        )

    def _log_growth_day(self, task_id: str, day: str, count: int, planned: list[datetime]) -> None:
        if count <= 0:
            logger.info("Growth day scheduled: %s date=%s count=0", task_id, day)
            return
        lines = []
        previous = planned[0].replace(hour=0, minute=0, second=0, microsecond=0)
        for index, planned_at in enumerate(planned, start=1):
            gap_seconds = max(int((planned_at - previous).total_seconds()), 0)
            quiet_mark = " quiet" if self._is_quiet_time(self._task_for_log(task_id), planned_at) else ""
            lines.append(
                "#{:02d} {} (+{}){}".format(
                    index,
                    planned_at.strftime("%Y-%m-%d %H:%M:%S %Z"),
                    self._format_duration(gap_seconds),
                    quiet_mark,
                )
            )
            previous = planned_at
        logger.info("Growth day plan for %s date=%s target_count=%s actual_count=%s:\n%s", task_id, day, count, len(planned), "\n".join(lines))

    def _task_for_log(self, task_id: str) -> dict[str, Any]:
        for task in self.config["tasks"]:
            if task["id"] == task_id:
                return task
        return {"quiet_period": self.config.get("quiet_period", DEFAULT_QUIET_PERIOD)}

    def _advance_growth_if_needed(self, task: dict[str, Any], schedule: dict[str, Any]) -> None:
        if schedule["type"] != "growth_quota_random":
            return
        state = self.db.get_growth_state(task["id"])
        if not state:
            return
        self.db.advance_growth_index(task["id"], int(state["current_index"]) + 1)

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
        if schedule["type"] == "quota_random":
            return f"quota {schedule.get('count', 1)} per {schedule.get('period', '24h')}"
        if schedule["type"] == "growth_quota_random":
            return f"growth quota max {schedule['max_count']} over {schedule.get('days', 30)}d"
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
                self._advance_quota_if_needed(task, self._schedule(task))
                self._advance_growth_if_needed(task, self._schedule(task))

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
        if "text_source" in action:
            text = await self._next_remote_text(task_id, index, action["text_source"])
        else:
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

    async def _next_remote_text(self, task_id: str, action_index: int, source: dict[str, Any]) -> str:
        source_key = self._text_source_key(source)
        state = self.db.get_text_cycle(task_id, action_index)
        if state and state["source_key"] == source_key:
            texts = [str(item).strip() for item in state["cycle_texts"] if str(item).strip()]
            next_index = int(state["next_index"])
            if texts and next_index < len(texts):
                self.db.advance_text_cycle(task_id, action_index, next_index + 1)
                return texts[next_index]

        texts, lease_id = await self._lease_or_reuse_remote_texts(task_id, action_index, source, source_key, state)
        self.db.set_text_cycle(task_id, action_index, source_key, texts, 1, lease_id)
        return texts[0]

    async def _lease_or_reuse_remote_texts(
        self,
        task_id: str,
        action_index: int,
        source: dict[str, Any],
        source_key: str,
        state: dict[str, Any] | None,
    ) -> tuple[list[str], str | None]:
        try:
            leased = await lease_remote_texts(source, task_id)
            return leased["texts"], leased.get("lease_id")
        except RemoteTextSourceError as exc:
            if state and state["source_key"] == source_key:
                cached = [str(item).strip() for item in state["cycle_texts"] if str(item).strip()]
                if cached:
                    logger.warning(
                        "Remote text lease failed, reusing cached cycle: task=%s action=%s error=%s",
                        task_id,
                        action_index,
                        exc,
                    )
                    return cached, str(state.get("lease_id") or "") or None
            raise

    def _text_source_key(self, source: dict[str, Any]) -> str:
        source_type = str(source.get("type", "remote_library")).strip()
        url = str(source.get("url", "")).strip().rstrip("/")
        library_id = str(source.get("library_id", "default")).strip() or "default"
        count = int(source.get("count", 1))
        return f"{source_type}|{url}|{library_id}|{count}"

    def _log_next_tasks(self) -> None:
        enabled = [t for t in self.config["tasks"] if t.get("enabled", True)]
        for task in sorted(enabled, key=lambda item: self._schedule_label(item)):
            logger.info("Enabled: %s %s -> %s", self._schedule_label(task), task.get("name", task["id"]), task["chat"])
