"""Centralized runtime configuration, storage path resolution, and structured logging."""

from __future__ import annotations

import json
import logging
import os
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)

DEFAULT_DEV_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
)


def get_app_env() -> str:
    return (os.getenv("APP_ENV") or "development").strip().lower()


def is_production() -> bool:
    return get_app_env() in {"production", "prod"}


def get_cors_origins() -> list[str]:
    raw = (os.getenv("CORS_ALLOW_ORIGINS") or "").strip()
    if not raw:
        return [] if is_production() else list(DEFAULT_DEV_ORIGINS)
    return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]


def get_document_storage_dir() -> Path:
    configured = (os.getenv("DOCUMENT_STORAGE_DIR") or "").strip()
    base = Path(configured) if configured else Path("data/uploads")
    resolved = base.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_max_upload_bytes() -> int:
    try:
        mb = int(os.getenv("MAX_UPLOAD_MB", "25"))
    except ValueError:
        mb = 25
    return max(1, mb) * 1024 * 1024


class JsonLogFormatter(logging.Formatter):
    """Structured single-line JSON log formatter for production log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        req_id = getattr(record, "request_id", None) or request_id_ctx.get()
        if req_id:
            payload["request_id"] = req_id
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging() -> None:
    """Configure application logging (JSON in production, readable text in dev)."""
    level_name = (os.getenv("LOG_LEVEL") or "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)
    log_format = (os.getenv("LOG_FORMAT") or ("json" if is_production() else "text")).strip().lower()

    root = logging.getLogger()
    root.setLevel(level)

    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        root.addHandler(handler)
    else:
        handler = root.handlers[0]

    if log_format == "json":
        handler.setFormatter(JsonLogFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
        )

    # Keep noisy HTTP client libraries at WARNING unless debugging
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
