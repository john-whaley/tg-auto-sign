import asyncio
import logging
import random
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .db import Database
from .telegram_client import TelegramUserClient, normalize_chat

logger = logging.getLogger(__name__)


class DailyScheduler:
    def __init__(self, config: dict[str, Any], db: Database, tg: TelegramUserClient):
        self.config = config
        self.db = db
        self.tg = tg
        self.timezone = ZoneInfo(config.get("timezone", "Asia/Shanghai"))
        self.default_wait = int(config.get("default_wait_seconds_after_command", 8))
        self.poll_seconds = int(config.get("poll_seconds", 20))

    async def run_forever(self) -> None:
        logger.info("调度器已启动，时区: %s", self.timezone.key)
        self._log_next_tasks()
        while True:
            await self.run_due_tasks()
            await asyncio.sleep(self.poll_seconds)

    async def run_due_tasks(self) -> None:
        now = datetime.now(self.timezone)
        run_date = now.date().isoformat()
        for task in self.config["tasks"]:
            if not task.get("enabled", True):
                continue
            if self._is_due(task, now) and not self.db.has_run(task["id"], run_date):
                run_id = self.db.start_run(task["id"], run_date, task["time"])
                if run_id is None:
                    continue
                await self._execute_task(run_id, task, run_date)

    def _is_due(self, task: dict[str, Any], now: datetime) -> bool:
        hour, minute = [int(part) for part in task["time"].split(":")]
        scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return scheduled <= now < scheduled + timedelta(minutes=2)

    async def _execute_task(self, run_id: int, task: dict[str, Any], run_date: str) -> None:
        name = task.get("name") or task["id"]
        chat = normalize_chat(task["chat"])
        logger.info("开始执行任务: %s [%s]", name, run_date)

        try:
            for index, action in enumerate(task["actions"], start=1):
                action_type = action["type"]
                if action_type == "checkin":
                    await self._run_checkin(run_id, index, chat, action)
                elif action_type == "message":
                    await self._run_message(run_id, index, task["id"], chat, action)
                else:
                    raise ValueError(f"未知 action type: {action_type}")

            self.db.finish_run(run_id, "success", "任务执行完成")
            logger.info("任务完成: %s", name)
        except Exception as exc:
            logger.exception("任务失败: %s", name)
            self.db.finish_run(run_id, "failed", str(exc))

    async def _run_checkin(self, run_id: int, index: int, chat: str | int, action: dict[str, Any]) -> None:
        text = str(action["text"]).strip()
        wait_seconds = int(action.get("wait_seconds", self.default_wait))
        response = await self.tg.send_checkin(chat, text, wait_seconds)
        keywords = [str(k) for k in action.get("success_keywords", []) if str(k).strip()]

        if keywords and not any(keyword in response for keyword in keywords):
            self.db.log_action(run_id, index, "checkin", "failed", text, response)
            raise RuntimeError(f"签到未命中 success_keywords，响应: {response or '无响应'}")

        self.db.log_action(run_id, index, "checkin", "success", text, response)
        logger.info("签到动作完成，响应: %s", response[:200] if response else "无响应")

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
        logger.info("发言动作完成: %s", text[:80])

    def _log_next_tasks(self) -> None:
        enabled = [t for t in self.config["tasks"] if t.get("enabled", True)]
        for task in sorted(enabled, key=lambda item: item["time"]):
            logger.info("已启用: %s %s -> %s", task["time"], task.get("name", task["id"]), task["chat"])
