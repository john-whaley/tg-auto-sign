import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


VALID_TIME_UNITS = {"s", "m", "h", "d"}
VALID_SCHEDULE_TYPES = {"fixed", "interval", "random_interval", "quota_random", "growth_quota_random"}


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
        _validate_time(task_id, task.get("time"))
        _validate_chat(task_id, task.get("chat"), task.get("time"))
        _validate_quiet_period(task_id, task.get("quiet_period"))
        actions = task.get("actions")
        if not isinstance(actions, list) or not actions:
            raise ConfigError(f"Task {task_id} must contain a non-empty actions list")
        for action in actions:
            _validate_action(task_id, action)

    return data


def _validate_chat(task_id: str, value: Any, time_value: Any) -> None:
    if isinstance(value, str):
        if not value.strip():
            raise ConfigError(f"Task {task_id} is missing chat")
        return

    if not isinstance(value, list) or not value:
        raise ConfigError(f"Task {task_id} chat must be a non-empty string or list")

    if not all(isinstance(item, str) and item.strip() for item in value):
        raise ConfigError(f"Task {task_id} chat list must contain only non-empty strings")

    if _schedule_type(time_value) == "fixed" and len(value) > 1:
        raise ConfigError(f"Task {task_id} fixed time does not support multiple chat values")


def _schedule_type(value: Any) -> str:
    if isinstance(value, str):
        return "fixed"
    if isinstance(value, dict):
        return str(value.get("type", "fixed"))
    return ""


def _validate_time(task_id: str, value: Any) -> None:
    if isinstance(value, str):
        if not _valid_hhmm(value):
            raise ConfigError(f"Task {task_id} time must be HH:MM, for example 08:20")
        return

    if not isinstance(value, dict):
        raise ConfigError(f"Task {task_id} time must be a HH:MM string or schedule object")

    schedule_type = value.get("type", "fixed")
    if schedule_type not in VALID_SCHEDULE_TYPES:
        raise ConfigError(f"Task {task_id} time.type must be fixed/interval/random_interval/quota_random/growth_quota_random")

    if schedule_type == "fixed":
        at = str(value.get("at", "")).strip()
        if not _valid_hhmm(at):
            raise ConfigError(f"Task {task_id} fixed time.at must be HH:MM, for example 21:35")
        return

    if schedule_type == "quota_random":
        _validate_quota_random(task_id, value)
        return

    if schedule_type == "growth_quota_random":
        _validate_growth_quota_random(task_id, value)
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


def _validate_quota_random(task_id: str, value: dict[str, Any]) -> None:
    period = str(value.get("period", "24h")).strip()
    if _duration_seconds(period) is None:
        raise ConfigError(f"Task {task_id} quota_random time.period must look like 10m/1h/1d")

    count = value.get("count", 1)
    if not isinstance(count, int) or count <= 0:
        raise ConfigError(f"Task {task_id} quota_random time.count must be a positive integer")

    min_gap_minutes = value.get("min_gap_minutes", 8)
    if not isinstance(min_gap_minutes, int) or min_gap_minutes < 8:
        raise ConfigError(f"Task {task_id} quota_random time.min_gap_minutes must be an integer >= 8")


def _validate_growth_quota_random(task_id: str, value: dict[str, Any]) -> None:
    days = value.get("days", 30)
    if not isinstance(days, int) or days <= 0:
        raise ConfigError(f"Task {task_id} growth_quota_random time.days must be a positive integer")

    max_count = value.get("max_count")
    if not isinstance(max_count, int) or max_count <= 0:
        raise ConfigError(f"Task {task_id} growth_quota_random time.max_count must be a positive integer")

    min_gap_minutes = value.get("min_gap_minutes", 8)
    if not isinstance(min_gap_minutes, int) or min_gap_minutes < 8:
        raise ConfigError(f"Task {task_id} growth_quota_random time.min_gap_minutes must be an integer >= 8")

    mode = value.get("mode", "sparse")
    if mode != "sparse":
        raise ConfigError(f"Task {task_id} growth_quota_random time.mode must be sparse")


def _duration_seconds(value: str) -> int | None:
    if len(value) < 2:
        return None
    unit = value[-1].lower()
    number = value[:-1]
    if unit not in VALID_TIME_UNITS or not number.isdigit():
        return None
    amount = int(number)
    if amount <= 0:
        return None
    return amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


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
        text_source = action.get("text_source")
        has_texts = isinstance(texts, list) and any(str(t).strip() for t in texts)
        has_source = isinstance(text_source, dict)
        if has_texts == has_source:
            raise ConfigError(f"Task {task_id} message action must contain exactly one of texts/text_source")
        if has_source:
            _validate_text_source(task_id, text_source)
        mode = action.get("mode", "fixed")
        if mode not in {"fixed", "rotate", "random"}:
            raise ConfigError(f"Task {task_id} message mode must be fixed/rotate/random")
        return

    raise ConfigError(f"Task {task_id} contains unknown action type: {action_type}")


def _validate_text_source(task_id: str, source: dict[str, Any]) -> None:
    source_type = str(source.get("type", "")).strip()
    if source_type != "remote_library":
        raise ConfigError(f"Task {task_id} text_source.type must be remote_library")
    if not str(source.get("url", "")).strip():
        raise ConfigError(f"Task {task_id} remote_library.url is required")
    if not str(source.get("library_id", "")).strip():
        raise ConfigError(f"Task {task_id} remote_library.library_id is required")
    count = source.get("count")
    if not isinstance(count, int) or count <= 0:
        raise ConfigError(f"Task {task_id} remote_library.count must be a positive integer")
    timeout = source.get("timeout_seconds", 10)
    if not isinstance(timeout, int) or timeout <= 0:
        raise ConfigError(f"Task {task_id} remote_library.timeout_seconds must be a positive integer")
