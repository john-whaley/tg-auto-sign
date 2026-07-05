import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    session_string: str
    config_path: Path
    db_path: Path
    log_level: str


class ConfigError(ValueError):
    pass


def load_settings() -> Settings:
    api_id_raw = os.getenv("TG_API_ID", "0")
    api_hash = os.getenv("TG_API_HASH", "").strip()

    try:
        api_id = int(api_id_raw)
    except ValueError as exc:
        raise ConfigError("TG_API_ID 必须是数字") from exc

    if not api_id or not api_hash:
        raise ConfigError("缺少 TG_API_ID 或 TG_API_HASH")

    return Settings(
        api_id=api_id,
        api_hash=api_hash,
        session_string=os.getenv("TG_SESSION", "").strip(),
        config_path=Path(os.getenv("CONFIG_PATH", "config/config.json")),
        db_path=Path(os.getenv("DB_PATH", "data/autosign.sqlite3")),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )


def load_task_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")

    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    tasks = data.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ConfigError("配置文件必须包含非空 tasks 列表")

    ids: set[str] = set()
    for index, task in enumerate(tasks, start=1):
        if not isinstance(task, dict):
            raise ConfigError(f"第 {index} 个 task 必须是对象")
        task_id = str(task.get("id", "")).strip()
        if not task_id:
            raise ConfigError(f"第 {index} 个 task 缺少 id")
        if task_id in ids:
            raise ConfigError(f"task id 重复: {task_id}")
        ids.add(task_id)
        if not str(task.get("chat", "")).strip():
            raise ConfigError(f"task {task_id} 缺少 chat")
        if not _valid_hhmm(str(task.get("time", ""))):
            raise ConfigError(f"task {task_id} 的 time 必须是 HH:MM，例如 08:20")
        actions = task.get("actions")
        if not isinstance(actions, list) or not actions:
            raise ConfigError(f"task {task_id} 必须包含非空 actions")
        for action in actions:
            _validate_action(task_id, action)

    return data


def _valid_hhmm(value: str) -> bool:
    if len(value) != 5 or value[2] != ":":
        return False
    try:
        hour = int(value[:2])
        minute = int(value[3:])
    except ValueError:
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59


def _validate_action(task_id: str, action: Any) -> None:
    if not isinstance(action, dict):
        raise ConfigError(f"task {task_id} 的 action 必须是对象")

    action_type = action.get("type")
    if action_type == "checkin":
        if not str(action.get("text", "")).strip():
            raise ConfigError(f"task {task_id} 的 checkin action 缺少 text")
        keywords = action.get("success_keywords", [])
        if keywords is not None and not isinstance(keywords, list):
            raise ConfigError(f"task {task_id} 的 success_keywords 必须是列表")
        return

    if action_type == "message":
        texts = action.get("texts")
        if not isinstance(texts, list) or not any(str(t).strip() for t in texts):
            raise ConfigError(f"task {task_id} 的 message action 必须包含 texts")
        mode = action.get("mode", "fixed")
        if mode not in {"fixed", "rotate", "random"}:
            raise ConfigError(f"task {task_id} 的 message mode 只能是 fixed/rotate/random")
        return

    raise ConfigError(f"task {task_id} 包含未知 action type: {action_type}")
