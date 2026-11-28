"""Small, dependency-free helpers shared across modules."""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def new_session_id() -> str:
    return uuid.uuid4().hex[:12]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_filename(name: str, default: str = "dataset.csv", max_len: int = 80) -> str:
    """Strip path components and unsafe characters from a user-supplied filename."""
    base = name.replace("\\", "/").split("/")[-1].strip()
    base = _SAFE_NAME.sub("_", base).strip("._")
    return (base or default)[:max_len]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
