import asyncio
import logging
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession

from .config import Settings

logger = logging.getLogger(__name__)


class TelegramUserClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client: TelegramClient | None = None

    async def connect(self) -> None:
        if self.settings.session_string:
            session = StringSession(self.settings.session_string)
            logger.info("使用 TG_SESSION 会话字符串")
        else:
            session_path = Path("data/telegram_session")
            session_path.parent.mkdir(parents=True, exist_ok=True)
            session = str(session_path)
            logger.info("使用本地会话文件: %s", session_path)

        self.client = TelegramClient(session, self.settings.api_id, self.settings.api_hash)
        await self.client.start()
        me = await self.client.get_me()
        logger.info("Telegram 登录成功: %s (@%s)", getattr(me, "first_name", ""), getattr(me, "username", ""))

    async def close(self) -> None:
        if self.client:
            await self.client.disconnect()

    async def send_text(self, chat: str, text: str) -> str:
        assert self.client is not None
        while True:
            try:
                msg = await self.client.send_message(chat, text)
                return getattr(msg, "raw_text", "") or text
            except FloodWaitError as exc:
                logger.warning("触发 FloodWait，等待 %s 秒", exc.seconds)
                await asyncio.sleep(exc.seconds)

    async def send_checkin(self, chat: str, text: str, wait_seconds: int) -> str:
        assert self.client is not None
        entity = await self.client.get_entity(chat)
        async with self.client.conversation(entity, timeout=max(wait_seconds + 20, 30)) as conv:
            while True:
                try:
                    await conv.send_message(text)
                    break
                except FloodWaitError as exc:
                    logger.warning("触发 FloodWait，等待 %s 秒", exc.seconds)
                    await asyncio.sleep(exc.seconds)

            try:
                response = await conv.get_response(timeout=wait_seconds)
            except asyncio.TimeoutError:
                return ""

            return (getattr(response, "raw_text", "") or "").strip()


def normalize_chat(raw: Any) -> str | int:
    value = str(raw).strip()
    if value.startswith("https://t.me/"):
        value = value.removeprefix("https://t.me/").strip("/")
    if value.startswith("@"):
        value = value[1:]
    if value.lstrip("-").isdigit():
        return int(value)
    return value
