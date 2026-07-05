import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from telethon import TelegramClient
from telethon.sessions import StringSession


async def main() -> None:
    api_id = int(os.getenv("TG_API_ID", "0"))
    api_hash = os.getenv("TG_API_HASH", "").strip()
    if not api_id or not api_hash:
        raise SystemExit("请先设置 TG_API_ID 和 TG_API_HASH")

    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        print("请按提示输入手机号、验证码和二步验证密码。")
        session = client.session.save()
        print("\nTG_SESSION=\n" + session)
        print("\n把上面的字符串填入 .env。不要公开它，它等同于你的 Telegram 登录态。")


if __name__ == "__main__":
    asyncio.run(main())
