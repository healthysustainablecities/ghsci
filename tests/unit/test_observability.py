"""Tier 2 — structured-logging correlation context (``ghsci.observability``)."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator

import pytest

from ghsci.observability import (
    CorrelationFilter,
    JsonLogFormatter,
    bind_log_context,
    configure_logging,
    current_log_context,
    log_context,
    reset_log_context,
    trace_id_from_traceparent,
)
from ghsci.settings import DeploymentConfig

pytestmark = pytest.mark.unit


def _record(msg: str = "m") -> logging.LogRecord:
    return logging.LogRecord("ghsci.test", logging.INFO, __file__, 1, msg, None, None)


@pytest.fixture
def _restore_root_logging() -> Iterator[None]:
    """Snapshot + restore the root logger (configure_logging mutates it)."""
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    try:
        yield
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)


def test_correlation_filter_injects_bound_fields() -> None:
    with log_context(request_id="req", trace_id="tr", run_id="run"):
        rec = _record()
        assert CorrelationFilter().filter(rec) is True
        assert rec.request_id == "req"  # type: ignore[attr-defined]
        assert rec.trace_id == "tr"  # type: ignore[attr-defined]
        assert rec.run_id == "run"  # type: ignore[attr-defined]
        # unbound dimensions present as None (so the formatter can omit them)
        assert rec.project_id is None  # type: ignore[attr-defined]


def test_correlation_filter_leaves_record_supplied_field_untouched() -> None:
    rec = _record()
    rec.request_id = "explicit"  # type: ignore[attr-defined]
    with log_context(request_id="ctx"):
        CorrelationFilter().filter(rec)
    assert rec.request_id == "explicit"  # type: ignore[attr-defined]


def test_json_formatter_includes_bound_and_omits_unbound() -> None:
    fmt = JsonLogFormatter()
    with log_context(request_id="req", trace_id="tr"):
        rec = _record("hello")
        CorrelationFilter().filter(rec)
        payload = json.loads(fmt.format(rec))
    assert payload["msg"] == "hello"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "ghsci.test"
    assert "ts" in payload
    assert payload["request_id"] == "req"
    assert payload["trace_id"] == "tr"
    # unbound correlation dimensions are omitted entirely, not null
    assert "run_id" not in payload
    assert "project_id" not in payload


def test_json_formatter_serializes_exception() -> None:
    fmt = JsonLogFormatter()
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        rec = logging.LogRecord(
            "ghsci.test", logging.ERROR, __file__, 1, "failed", None, sys.exc_info()
        )
    payload = json.loads(fmt.format(rec))
    assert "ValueError: boom" in payload["exc_info"]


def test_log_context_resets_on_exit() -> None:
    assert current_log_context() == {}
    with log_context(request_id="x"):
        assert current_log_context()["request_id"] == "x"
    assert current_log_context() == {}


def test_bind_log_context_merges_and_stringifies() -> None:
    t1 = bind_log_context(request_id="a")
    try:
        t2 = bind_log_context(run_id=123)  # non-str values are stringified
        try:
            assert current_log_context() == {"request_id": "a", "run_id": "123"}
        finally:
            reset_log_context(t2)
        assert current_log_context() == {"request_id": "a"}
    finally:
        reset_log_context(t1)
    assert current_log_context() == {}


def test_bind_log_context_drops_none_values() -> None:
    with log_context(request_id="a", trace_id=None):
        assert current_log_context() == {"request_id": "a"}


@pytest.mark.parametrize(
    "traceparent,expected",
    [
        (
            "00-deadbeefcafe0000deadbeefcafe0000-1111222233334444-01",
            "deadbeefcafe0000deadbeefcafe0000",
        ),
        (None, None),
        ("", None),
        ("garbage", None),
        ("00--1111222233334444-01", None),  # empty trace-id segment
    ],
)
def test_trace_id_from_traceparent(
    traceparent: str | None, expected: str | None
) -> None:
    assert trace_id_from_traceparent(traceparent) == expected


def test_configure_logging_json_emits_one_correlated_object(
    _restore_root_logging: None,
) -> None:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {"allow_unrestricted_uploads": True},
            "logging": {"format": "json", "level": "INFO"},
        }
    )
    configure_logging(deployment)
    buf = io.StringIO()
    logging.getLogger().handlers[0].stream = buf  # type: ignore[attr-defined]
    with log_context(request_id="req-9", trace_id="tr-9"):
        logging.getLogger("ghsci.x").warning("boom")
    payload = json.loads(buf.getvalue().strip())
    assert payload["level"] == "WARNING"
    assert payload["logger"] == "ghsci.x"
    assert payload["msg"] == "boom"
    assert payload["request_id"] == "req-9"
    assert payload["trace_id"] == "tr-9"


def test_configure_logging_text_mode_is_not_json(_restore_root_logging: None) -> None:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {"allow_unrestricted_uploads": True},
            "logging": {"format": "text"},
        }
    )
    configure_logging(deployment)
    buf = io.StringIO()
    logging.getLogger().handlers[0].stream = buf  # type: ignore[attr-defined]
    logging.getLogger("ghsci.x").warning("plain")
    line = buf.getvalue().strip()
    assert "plain" in line
    with pytest.raises(json.JSONDecodeError):
        json.loads(line)
