import argparse
import random
import secrets
from pathlib import Path


DEVICE_MODELS = [
    "Desktop",
    "Workstation",
    "ThinkPad",
    "MiniPC",
    "HomeServer",
    "OfficePC",
]

SYSTEM_VERSIONS = [
    "Debian 12",
    "Ubuntu 22.04",
    "Ubuntu 24.04",
    "Fedora 40",
    "Linux x86_64",
]

APP_VERSIONS = [
    "AutoSign 1.0",
    "AutoSign 1.1",
    "Telegram Desktop 5.1",
    "Telegram Desktop 5.2",
]

LANGS = [
    ("zh", "zh-CN"),
    ("en", "en-US"),
]

PROFILE_KEYS = {
    "TG_DEVICE_MODEL",
    "TG_SYSTEM_VERSION",
    "TG_APP_VERSION",
    "TG_LANG_CODE",
    "TG_SYSTEM_LANG_CODE",
}

DEFAULT_PROFILE_VALUES = {
    "TG_DEVICE_MODEL": "Desktop",
    "TG_SYSTEM_VERSION": "Linux",
    "TG_APP_VERSION": "AutoSign 1.0",
    "TG_LANG_CODE": "zh",
    "TG_SYSTEM_LANG_CODE": "zh-CN",
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a stable Telegram client profile and write it to .env."
    )
    parser.add_argument("--env-file", default=".env", help="Path to env file. Default: .env")
    parser.add_argument("--force", action="store_true", help="Overwrite existing profile values")
    args = parser.parse_args()

    env_path = Path(args.env_file)
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    existing = _parse_env(lines)
    profile = _generate_profile()
    merged = _merge_env(lines, existing, profile, args.force)

    env_path.write_text("\n".join(merged).rstrip() + "\n", encoding="utf-8")

    print(f"Client profile written to: {env_path}")
    for key in sorted(PROFILE_KEYS):
        value = profile[key] if _should_replace(key, existing, args.force) else existing[key]
        print(f"{key}={value}")


def _generate_profile() -> dict[str, str]:
    suffix = secrets.token_hex(2).upper()
    lang_code, system_lang_code = random.choice(LANGS)
    return {
        "TG_DEVICE_MODEL": f"{random.choice(DEVICE_MODELS)}-{suffix}",
        "TG_SYSTEM_VERSION": random.choice(SYSTEM_VERSIONS),
        "TG_APP_VERSION": random.choice(APP_VERSIONS),
        "TG_LANG_CODE": lang_code,
        "TG_SYSTEM_LANG_CODE": system_lang_code,
    }


def _parse_env(lines: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _merge_env(
    lines: list[str],
    existing: dict[str, str],
    profile: dict[str, str],
    force: bool,
) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()

    for line in lines:
        stripped = line.strip()
        if "=" not in stripped or stripped.startswith("#"):
            output.append(line)
            continue
        key, _ = stripped.split("=", 1)
        key = key.strip()
        if key in PROFILE_KEYS:
            seen.add(key)
            if _should_replace(key, existing, force):
                output.append(f"{key}={profile[key]}")
            else:
                output.append(line)
        else:
            output.append(line)

    missing = [key for key in sorted(PROFILE_KEYS) if key not in seen]
    if missing:
        if output and output[-1].strip():
            output.append("")
        output.append("# Stable Telegram client profile. Generate once and keep it unchanged.")
        for key in missing:
            output.append(f"{key}={profile[key]}")

    return output


def _should_replace(key: str, existing: dict[str, str], force: bool) -> bool:
    if force:
        return True
    current = existing.get(key, "")
    if not current:
        return True
    return current == DEFAULT_PROFILE_VALUES.get(key)


if __name__ == "__main__":
    main()
