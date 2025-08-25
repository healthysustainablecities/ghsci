from __future__ import annotations

import json
import logging
import sys
from typing import Any, Dict
import contextvars
from datetime import datetime, timezone


# Request-scoped context for logging correlation
request_context: contextvars.ContextVar[Dict[str, Any]] = contextvars.ContextVar(
    "request_context", default={}
)


class RequestContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        ctx = request_context.get({})
        for key, value in ctx.items():
            setattr(record, key, value)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "time": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Common HTTP fields when present
        for key in ("request_id", "method", "path"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val
        # Attach extras if provided
        if record.args and isinstance(record.args, dict):
            payload.update(record.args)
        return json.dumps(payload, ensure_ascii=False)


_configured = False


def configure_json_logging(level: int = logging.INFO) -> None:
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RequestContextFilter())

    root = logging.getLogger()
    root.handlers[:] = []
    root.addHandler(handler)
    root.setLevel(level)

    # Keep third-party loggers quiet unless explicitly needed
    logging.getLogger("uvicorn").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    _configured = True


__all__ = [
    "configure_json_logging",
    "request_context",
]


