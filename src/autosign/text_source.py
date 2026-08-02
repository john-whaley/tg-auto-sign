import asyncio
import json
import logging
import os
from typing import Any
from urllib import error, request

logger = logging.getLogger(__name__)


class RemoteTextSourceError(RuntimeError):
    pass


async def lease_remote_texts(source: dict[str, Any], task_id: str) -> dict[str, Any]:
    return await asyncio.to_thread(_lease_remote_texts_sync, source, task_id)


def _lease_remote_texts_sync(source: dict[str, Any], task_id: str) -> dict[str, Any]:
    base_url = str(source.get("url", "")).strip().rstrip("/")
    library_id = str(source.get("library_id", "default")).strip() or "default"
    count = int(source.get("count", 1))
    timeout = int(source.get("timeout_seconds", 10))
    token = _source_token(source)

    if not base_url:
        raise RemoteTextSourceError("remote_library.url is empty")
    if count <= 0:
        raise RemoteTextSourceError("remote_library.count must be greater than 0")
    if not token:
        raise RemoteTextSourceError("remote_library token is empty")

    url = f"{base_url}/api/libraries/{library_id}/lease"
    payload = json.dumps(
        {
            "count": count,
            "client_id": str(source.get("client_id", "autosign")).strip() or "autosign",
            "task_id": task_id,
        }
    ).encode("utf-8")
    req = request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )

    try:
        with request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RemoteTextSourceError(f"remote_library HTTP {exc.code}: {detail}") from exc
    except error.URLError as exc:
        raise RemoteTextSourceError(f"remote_library request failed: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RemoteTextSourceError("remote_library request timed out") from exc

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RemoteTextSourceError("remote_library returned invalid JSON") from exc

    texts = [str(item).strip() for item in data.get("texts", []) if str(item).strip()]
    if not texts:
        raise RemoteTextSourceError("remote_library returned empty texts")

    logger.info(
        "Remote texts leased: library=%s count=%s lease_id=%s repeated=%s",
        library_id,
        len(texts),
        data.get("lease_id"),
        data.get("repeated"),
    )
    return {"texts": texts, "lease_id": str(data.get("lease_id", "")) or None}


def _source_token(source: dict[str, Any]) -> str:
    token = str(source.get("token", "")).strip()
    if token:
        return token
    token_env = str(source.get("token_env", "TEXTS_API_TOKEN")).strip()
    return os.getenv(token_env, "").strip()
