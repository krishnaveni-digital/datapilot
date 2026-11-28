"""Logging setup. Secrets are redacted from every record before it is emitted."""
from __future__ import annotations

import logging
import sys

from utils.security import redact_secrets


class RedactSecretsFilter(logging.Filter):
    """One redaction implementation for logs and the UI (utils.security.redact_secrets)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = redact_secrets(record.getMessage()), None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
            record.exc_info = None   # the redacted text replaces the raw traceback
        return True


_configured = False


def setup_logging(level: str = "INFO") -> None:
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    handler.addFilter(RedactSecretsFilter())
    root = logging.getLogger()
    root.setLevel(level.upper())
    root.addHandler(handler)
    # AutoGen emits very verbose event logs at INFO; keep them at WARNING.
    for noisy in ("autogen_core", "autogen_agentchat", "httpx", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
