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
            logger.info("Using TG_SESSION string")
        else:
            session_path = Path("data/telegram_session")
            session_path.parent.mkdir(parents=True, exist_ok=True)
            session = str(session_path)
            logger.info("Using local session file: %s", session_path)

        self.client = TelegramClient(
            session,
            self.settings.api_id,
            self.settings.api_hash,
            device_model=self.settings.device_model,
            system_version=self.settings.system_version,
            app_version=self.settings.app_version,
            lang_code=self.settings.lang_code,
            system_lang_code=self.settings.system_lang_code,
        )
        await self.client.start()
        me = await self.client.get_me()
        logger.info(
            "Telegram login ok: %s (@%s), client=%s / %s / %s",
            getattr(me, "first_name", ""),
            getattr(me, "username", ""),
            self.settings.device_model,
            self.settings.system_version,
            self.settings.app_version,
        )

    async def close(self) -> None:
        if self.client:
            await self.client.disconnect()

    async def send_text(self, chat: str | int, text: str) -> str:
        assert self.client is not None
        while True:
            try:
                msg = await self.client.send_message(chat, text)
                return getattr(msg, "raw_text", "") or text
            except FloodWaitError as exc:
                logger.warning("FloodWait: sleeping %s seconds", exc.seconds)
                await asyncio.sleep(exc.seconds)

    async def send_checkin(self, chat: str | int, text: str, wait_seconds: int) -> str:
        assert self.client is not None
        entity = await self.client.get_entity(chat)
        async with self.client.conversation(entity, timeout=max(wait_seconds + 20, 30)) as conv:
            while True:
                try:
                    await conv.send_message(text)
                    break
                except FloodWaitError as exc:
                    logger.warning("FloodWait: sleeping %s seconds", exc.seconds)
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
