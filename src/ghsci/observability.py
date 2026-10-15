"""Structured logging + correlation-ID context — observability by default.

Per ``docs/architecture/17_API_DESIGN.md``: every log record carries the
request / trace / run correlation IDs so a line can be tied to its request, its
run, and — across the apply-worker subprocess boundary — its originating trace.

Mechanism (stdlib ``logging`` only, no dependency; existing
``logging.getLogger(...).info(...)`` calls need no change):

- correlation fields live in a ``contextvars.ContextVar`` (propagates across
  ``await`` within a task and is copied into child tasks/threads);
- the request middleware and the apply worker bind the fields they know;
- :class:`CorrelationFilter` injects the current context onto every ``LogRecord``;
- :class:`JsonLogFormatter` serializes one JSON object per record.

The composition root (API startup + the worker ``main``) calls
:func:`configure_logging` once per process.
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, TextIO

# The correlation dimensions carried on every record (when bound). request/trace
# come from the API middleware; run/project/task/worker_pid from the orchestrator
# + apply worker. A field absent from the current context is simply omitted.
CORRELATION_FIELDS: tuple[str, ...] = (
    "request_id",
    "trace_id",
    "run_id",
    "project_id",
    "task_id",
    "worker_pid",
    "incident_id",
)

# Structured payload fields, kept SEPARATE from the correlation dimensions above
# rather than merged into one list.
#
# Correlation context is string-valued and propagates through a ContextVar —
# it answers "which run/request is this?". Structured extras are per-record
# measurements that must keep their native types: a feature count has to survive
# as an int and ``database_invalidated`` as a bool, or the resulting log is
# useless for anything quantitative. Merging the two would force one filter and
# one type discipline onto both.
#
# Anything outside BOTH lists is dropped by the formatter. That is deliberate
# (it keeps arbitrary object dicts out of the log), but it is also a trap for
# anyone adding a new ``extra=`` key and wondering where it went — hence this
# note and the one on ``JsonLogFormatter``.
STRUCTURED_LOG_FIELDS: tuple[str, ...] = (
    "event",
    "component",
    "operation",
    "loader_role",
    "duration_ms",
    "feature_count",
    "relationship_count",
    "observation_count",
    "duckdb_version",
    "spatial_version",
    "database_invalidated",
    "retryable",
    "indicator_slug",
    "out_of_bounds_count",
    "input_bytes",
    "output_bytes",
    "network_builder",
    "network_builder_used",
    "fallback_used",
    "error_code",
    "edge_count",
    "node_count",
    "peak_rss_bytes",
    "spill_bytes",
    "stage_seconds",
)

# ``default=None`` not ``{}``: a mutable ContextVar default is shared across all
# contexts (ruff B039) — readers coalesce ``None`` to an empty dict.
_log_context: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "ghsci_log_context", default=None
)


def bind_log_context(**fields: Any) -> contextvars.Token[dict[str, str] | None]:
    """Merge non-``None`` correlation ``fields`` into the current context.

    Returns a token; pass it to :func:`reset_log_context` to restore (or use the
    :func:`log_context` context manager, which does that for you)."""
    merged = {
        **(_log_context.get() or {}),
        **{k: str(v) for k, v in fields.items() if v is not None},
    }
    return _log_context.set(merged)


def reset_log_context(token: contextvars.Token[dict[str, str] | None]) -> None:
    _log_context.reset(token)


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """Bind correlation ``fields`` for the duration of the ``with`` block."""
    token = bind_log_context(**fields)
    try:
        yield
    finally:
        reset_log_context(token)


def current_log_context() -> dict[str, str]:
    """A copy of the currently-bound correlation fields (for tests / inspection)."""
    return dict(_log_context.get() or {})


def trace_id_from_traceparent(traceparent: str | None) -> str | None:
    """Extract the 32-hex trace-id from a W3C ``traceparent`` (``00-<trace>-<span>-01``)."""
    if not traceparent:
        return None
    parts = traceparent.split("-")
    return parts[1] if len(parts) >= 2 and parts[1] else None


class CorrelationFilter(logging.Filter):
    """Inject the current correlation context onto each ``LogRecord``.

    A field already set on the record (e.g. via ``extra=``) is left untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _log_context.get() or {}
        for field in CORRELATION_FIELDS:
            if field not in record.__dict__:
                record.__dict__[field] = ctx.get(field)
        return True


class JsonLogFormatter(logging.Formatter):
    """One JSON object per record: ts, level, logger, msg, bound correlation
    fields, allow-listed structured fields, and the exception (when present).

    Fields outside ``CORRELATION_FIELDS`` and ``STRUCTURED_LOG_FIELDS`` are
    **silently dropped**. That is intentional — it keeps arbitrary object dicts
    and accidental payloads out of the log — but it surprises people: passing a
    new key via ``extra=`` produces no error and no output. Add the key to the
    appropriate list above.

    Structured fields keep their NATIVE types (int, float, bool), unlike the
    string-valued correlation dimensions, so counts and durations stay usable as
    numbers rather than being stringified.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for field in CORRELATION_FIELDS:
            value = record.__dict__.get(field)
            if value is not None:
                payload[field] = value
        for field in STRUCTURED_LOG_FIELDS:
            if field in record.__dict__:
                # Membership test, not a None check: ``False`` and ``0`` are
                # meaningful values here (``retryable=False``,
                # ``feature_count=0``) and must not be dropped as falsy.
                payload[field] = record.__dict__[field]
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class _StderrHandler(logging.StreamHandler[TextIO]):
    """A ``StreamHandler`` that writes to ``sys.stderr`` as it is at EMIT time.

    ``logging.StreamHandler()`` keeps the stream object current at construction.
    Whatever swaps ``sys.stderr`` and later closes the replacement — pytest's
    ``capsys`` does, at the end of every test that requests it — leaves such a
    root handler writing to a closed file: each later record raises inside
    ``emit`` and prints ``--- Logging error ---`` instead. A deployment never
    swaps ``sys.stderr``, so there the two handlers write the same bytes. This is
    the stdlib's own ``logging.lastResort`` arrangement, which is private.
    """

    def __init__(self) -> None:
        # Skip StreamHandler.__init__: it assigns the stream this property derives.
        logging.Handler.__init__(self)

    @property
    def stream(self) -> TextIO:  # type: ignore[override]  # read-only on purpose
        return sys.stderr


def configure_logging(deployment: Any) -> None:
    """Configure the root logger from ``deployment.logging`` (idempotent).

    Installs a single stderr handler carrying the correlation filter and the
    chosen formatter (``json`` | ``text``) at the configured level. Called once
    per process at the composition root — API startup and the apply worker's
    ``main`` — so both the API and the subprocess emit correlated records."""
    settings = deployment.logging
    root = logging.getLogger()
    root.handlers.clear()
    handler = _StderrHandler()
    handler.addFilter(CorrelationFilter())
    if settings.format == "json":
        handler.setFormatter(JsonLogFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )
    root.addHandler(handler)
    root.setLevel(settings.level)
    # httpx logs every request's full URL at INFO; a pasted link's query string
    # may carry a key. Their warnings and errors still come through.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(max(logging.WARNING, root.level))
