import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


VALID_TIME_UNITS = {"s", "m", "h", "d"}
VALID_SCHEDULE_TYPES = {"fixed", "interval", "random_interval"}


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    session_string: str
    config_path: Path
    db_path: Path
    log_level: str
    device_model: str
    system_version: str
    app_version: str
    lang_code: str
    system_lang_code: str


class ConfigError(ValueError):
    pass


def load_settings() -> Settings:
    api_id_raw = os.getenv("TG_API_ID", "0")
    api_hash = os.getenv("TG_API_HASH", "").strip()

    try:
        api_id = int(api_id_raw)
    except ValueError as exc:
        raise ConfigError("TG_API_ID must be a number") from exc

    if not api_id or not api_hash:
        raise ConfigError("Missing TG_API_ID or TG_API_HASH")

    return Settings(
        api_id=api_id,
        api_hash=api_hash,
        session_string=os.getenv("TG_SESSION", "").strip(),
        config_path=Path(os.getenv("CONFIG_PATH", "config/config.json")),
        db_path=Path(os.getenv("DB_PATH", "data/autosign.sqlite3")),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        device_model=os.getenv("TG_DEVICE_MODEL", "Desktop").strip() or "Desktop",
        system_version=os.getenv("TG_SYSTEM_VERSION", "Linux").strip() or "Linux",
        app_version=os.getenv("TG_APP_VERSION", "AutoSign 1.0").strip() or "AutoSign 1.0",
        lang_code=os.getenv("TG_LANG_CODE", "zh").strip() or "zh",
        system_lang_code=os.getenv("TG_SYSTEM_LANG_CODE", "zh-CN").strip() or "zh-CN",
    )


def load_task_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Config file does not exist: {path}")

    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    _validate_quiet_period("global", data.get("quiet_period"))
    _validate_gap_minutes(data.get("fixed_message_gap_minutes", 3))

    tasks = data.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ConfigError("Config file must contain a non-empty tasks list")

    ids: set[str] = set()
    for index, task in enumerate(tasks, start=1):
        if not isinstance(task, dict):
            raise ConfigError(f"Task #{index} must be an object")
        task_id = str(task.get("id", "")).strip()
        if not task_id:
            raise ConfigError(f"Task #{index} is missing id")
        if task_id in ids:
            raise ConfigError(f"Duplicate task id: {task_id}")
        ids.add(task_id)
        if not str(task.get("chat", "")).strip():
            raise ConfigError(f"Task {task_id} is missing chat")
        _validate_time(task_id, task.get("time"))
        _validate_quiet_period(task_id, task.get("quiet_period"))
        actions = task.get("actions")
        if not isinstance(actions, list) or not actions:
            raise ConfigError(f"Task {task_id} must contain a non-empty actions list")
        for action in actions:
            _validate_action(task_id, action)

    return data


def _validate_time(task_id: str, value: Any) -> None:
    if isinstance(value, str):
        if not _valid_hhmm(value):
            raise ConfigError(f"Task {task_id} time must be HH:MM, for example 08:20")
        return

    if not isinstance(value, dict):
        raise ConfigError(f"Task {task_id} time must be a HH:MM string or schedule object")

    schedule_type = value.get("type", "fixed")
    if schedule_type not in VALID_SCHEDULE_TYPES:
        raise ConfigError(f"Task {task_id} time.type must be fixed/interval/random_interval")

    if schedule_type == "fixed":
        at = str(value.get("at", "")).strip()
        if not _valid_hhmm(at):
            raise ConfigError(f"Task {task_id} fixed time.at must be HH:MM, for example 21:35")
        return

    unit = str(value.get("unit", "")).strip().lower()
    if unit not in VALID_TIME_UNITS:
        raise ConfigError(f"Task {task_id} time.unit must be one of s/m/h/d")

    start_at = value.get("start_at")
    if start_at is not None and not _valid_hhmm(str(start_at).strip()):
        raise ConfigError(f"Task {task_id} time.start_at must be HH:MM, for example 02:30")

    if schedule_type == "interval":
        every = value.get("every")
        if not isinstance(every, int) or every <= 0:
            raise ConfigError(f"Task {task_id} interval time.every must be a positive integer")
        return

    values = value.get("values")
    if not isinstance(values, list) or not values:
        raise ConfigError(f"Task {task_id} random_interval time.values must be a non-empty list")
    if not all(isinstance(item, int) and item > 0 for item in values):
        raise ConfigError(f"Task {task_id} random_interval time.values must contain only positive integers")


def _validate_quiet_period(scope: str, value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, dict):
        raise ConfigError(f"{scope} quiet_period must be an object")
    if value.get("enabled", True) is False:
        return
    start = str(value.get("start", "")).strip()
    end = str(value.get("end", "")).strip()
    if not _valid_hhmm(start) or not _valid_hhmm(end):
        raise ConfigError(f"{scope} quiet_period start/end must be HH:MM")


def _validate_gap_minutes(value: Any) -> None:
    if not isinstance(value, int) or value < 0:
        raise ConfigError("fixed_message_gap_minutes must be a non-negative integer")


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
        raise ConfigError(f"Task {task_id} action must be an object")

    action_type = action.get("type")
    if action_type == "checkin":
        if not str(action.get("text", "")).strip():
            raise ConfigError(f"Task {task_id} checkin action is missing text")
        keywords = action.get("success_keywords", [])
        if keywords is not None and not isinstance(keywords, list):
            raise ConfigError(f"Task {task_id} success_keywords must be a list")
        return

    if action_type == "message":
        texts = action.get("texts")
        if not isinstance(texts, list) or not any(str(t).strip() for t in texts):
            raise ConfigError(f"Task {task_id} message action must contain texts")
        mode = action.get("mode", "fixed")
        if mode not in {"fixed", "rotate", "random"}:
            raise ConfigError(f"Task {task_id} message mode must be fixed/rotate/random")
        return

    raise ConfigError(f"Task {task_id} contains unknown action type: {action_type}")
