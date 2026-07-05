import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from autosign.config import ConfigError, load_task_config


def main() -> None:
    path = Path(os.getenv("CONFIG_PATH", "config/config.json"))
    try:
        config = load_task_config(path)
    except ConfigError as exc:
        raise SystemExit(f"配置错误: {exc}") from exc

    enabled = [task for task in config["tasks"] if task.get("enabled", True)]
    print(f"配置有效: {path}")
    print(f"任务总数: {len(config['tasks'])}，启用: {len(enabled)}")
    for task in sorted(enabled, key=lambda item: str(item["time"])):
        print(f"- {task['time']} {task.get('name', task['id'])} -> {task['chat']}")


if __name__ == "__main__":
    main()
