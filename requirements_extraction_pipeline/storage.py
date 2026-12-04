"""Small, atomic, UTF-8 artifact helpers."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypeVar


_T = TypeVar("_T")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def file_hash(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


# Windows readers and scanners can briefly deny replacement, and opening a file
# during replacement can also fail. Permanent permission failures still surface.
_FILE_ACCESS_DELAYS = (0.01, 0.02, 0.04, 0.08, 0.16, 0.2, 0.2, 0.2, 0.2, 0.2, 0.2)


def _retry_permission_error(path: Path, action: str, operation: Callable[[], _T]) -> _T:
    for delay in (*_FILE_ACCESS_DELAYS, None):
        try:
            return operation()
        except PermissionError as exc:
            if delay is None:
                raise PermissionError(
                    exc.errno,
                    f"Cannot {action} {path}; another program may be holding it open, "
                    "or access is denied.",
                    str(path),
                ) from exc
            time.sleep(delay)


def write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        _retry_permission_error(path, "update", lambda: os.replace(temporary, path))
    finally:
        # Never remove or truncate the previous destination on failure.
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def write_json(path: Path, value: Any) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path) -> Any:
    path = Path(path)
    text = _retry_permission_error(path, "read", lambda: path.read_text(encoding="utf-8"))
    return json.loads(text)


def write_jsonl(path: Path, values: list[dict]) -> None:
    write_text(path, "".join(json.dumps(v, ensure_ascii=False) + "\n" for v in values))


def read_jsonl(path: Path) -> list[dict]:
    path = Path(path)
    text = _retry_permission_error(path, "read", lambda: path.read_text(encoding="utf-8"))
    return [json.loads(line) for line in text.splitlines() if line.strip()]

