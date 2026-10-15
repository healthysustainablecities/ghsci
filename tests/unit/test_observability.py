"""Tier 2 — structured-logging correlation context (``ghsci.observability``)."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from contextlib import redirect_stderr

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
    saved_quiet = {n: logging.getLogger(n).level for n in ("httpx", "httpcore")}
    try:
        yield
    finally:
        root.handlers[:] = saved_handlers
        root.setLevel(saved_level)
        for name, level in saved_quiet.items():
            logging.getLogger(name).setLevel(level)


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
    with redirect_stderr(buf), log_context(request_id="req-9", trace_id="tr-9"):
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
    with redirect_stderr(buf):
        logging.getLogger("ghsci.x").warning("plain")
    line = buf.getvalue().strip()
    assert "plain" in line
    with pytest.raises(json.JSONDecodeError):
        json.loads(line)


def test_configure_logging_outlives_the_stderr_it_was_configured_under(
    _restore_root_logging: None,
) -> None:
    """A test that builds the deployment app under ``capsys`` configures logging
    while ``sys.stderr`` is capsys's stream, which is closed when that test ends.
    A handler holding that stream turned every later record in the worker into
    ``--- Logging error ---``; it must write to the stderr of the moment."""
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {"allow_unrestricted_uploads": True},
            "logging": {"format": "json"},
        }
    )
    captured = io.StringIO()
    with redirect_stderr(captured):
        configure_logging(deployment)
    captured.close()
    later = io.StringIO()
    with redirect_stderr(later):
        logging.getLogger("ghsci.x").warning("after the capture closed")
    assert json.loads(later.getvalue())["msg"] == "after the capture closed"


@pytest.mark.unit
def test_structured_fields_keep_their_native_types() -> None:
    """Counts and flags must survive as numbers and booleans.

    They live in a list SEPARATE from the correlation dimensions precisely so
    they can: correlation context is string-valued and contextvar-propagated,
    while these are per-record measurements. Stringifying them would make the
    log useless for anything quantitative.
    """
    record = logging.LogRecord("t", logging.INFO, "p", 1, "msg", None, None)
    record.__dict__.update(
        {
            "feature_count": 33598,
            "duration_ms": 12.5,
            "database_invalidated": True,
            "retryable": False,
        }
    )

    payload = json.loads(JsonLogFormatter().format(record))

    assert payload["feature_count"] == 33598
    assert isinstance(payload["feature_count"], int)
    assert payload["duration_ms"] == 12.5
    assert payload["database_invalidated"] is True
    # Membership test, not truthiness: `False` and `0` are meaningful values
    # here and a falsy-check would silently drop them.
    assert payload["retryable"] is False


@pytest.mark.unit
def test_zero_and_false_structured_values_are_not_dropped() -> None:
    record = logging.LogRecord("t", logging.INFO, "p", 1, "msg", None, None)
    record.__dict__.update({"feature_count": 0, "database_invalidated": False})

    payload = json.loads(JsonLogFormatter().format(record))

    assert payload["feature_count"] == 0
    assert payload["database_invalidated"] is False


@pytest.mark.unit
def test_unlisted_extra_fields_are_dropped() -> None:
    """Deliberate — it keeps arbitrary object dicts out of the log. Documented
    because it surprises people: an unknown ``extra=`` key produces no error and
    no output."""
    record = logging.LogRecord("t", logging.INFO, "p", 1, "msg", None, None)
    record.__dict__["some_unlisted_key"] = "value"

    payload = json.loads(JsonLogFormatter().format(record))

    assert "some_unlisted_key" not in payload


def test_request_urls_from_httpx_stay_out_of_the_logs(
    _restore_root_logging: None,
) -> None:
    """httpx logs every request's full URL at INFO, query string and all (a pasted
    link's key); at the default level those lines must not reach the log."""
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {"allow_unrestricted_uploads": True},
            "logging": {"format": "text", "level": "INFO"},
        }
    )
    configure_logging(deployment)
    buf = io.StringIO()
    with redirect_stderr(buf):
        logging.getLogger("httpx").info(
            "HTTP Request: GET https://h/g.zip?api_key=s3cret"
        )
        logging.getLogger("httpcore.http11").info("send_request_headers.started")
        logging.getLogger("httpx").warning("kept")
    assert "s3cret" not in buf.getvalue()
    assert "send_request_headers" not in buf.getvalue()
    assert "kept" in buf.getvalue()
