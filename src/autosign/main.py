import asyncio
import logging

from .config import ConfigError, load_settings, load_task_config
from .db import Database
from .scheduler import DailyScheduler
from .telegram_client import TelegramUserClient


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="[%(asctime)s] [%(levelname)s] %(message)s",
        datefmt="%Y/%m/%d %H:%M:%S",
    )


async def amain() -> None:
    settings = load_settings()
    setup_logging(settings.log_level)

    config = load_task_config(settings.config_path)
    db = Database(settings.db_path)
    tg = TelegramUserClient(settings)

    try:
        db.migrate()
        await tg.connect()
        scheduler = DailyScheduler(config, db, tg)
        await scheduler.run_forever()
    finally:
        await tg.close()
        db.close()


def main() -> None:
    try:
        asyncio.run(amain())
    except ConfigError as exc:
        logging.basicConfig(level=logging.ERROR, format="[%(asctime)s] [%(levelname)s] %(message)s")
        logging.error("配置错误: %s", exc)
        raise SystemExit(1)
    except KeyboardInterrupt:
        logging.info("用户中断程序")
        raise SystemExit(0)


if __name__ == "__main__":
    main()
