"""Tier 2 — no secret shape survives into a log line or a stored run (plan SEC-7).

One corpus of the shapes a credential takes in this application's text: auth
headers, URL userinfo and query strings, settings named after their secret, and
the token formats that announce themselves. Each must be unreadable in the three
places text leaves the process: what the Redactor stores (runs, tasks,
incidents), what the app's own handler logs (JSON and text, tracebacks
included), and what uvicorn's access log writes, which has handlers of its own
and never reaches the root logger.

Identifiers that only look like credentials stay readable: an incident that
hides its own cache key or error code is no use to anyone.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from ghsci.observability import configure_logging
from ghsci.redaction import Redactor, redact_secrets

pytestmark = pytest.mark.unit

_S = "Zq81xW0pLm3vTt9Rk2Yd"  # the secret every case hides
_JWT = f"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ{_S}.{_S}"

CORPUS: list[tuple[str, str]] = [
    ("bearer header", f"Authorization: Bearer {_S}"),
    ("basic header", f"authorization=Basic {_S}"),
    ("quoted header", f"curl -H 'Authorization: Bearer {_S}' https://x.org"),
    ("proxy header", f"Proxy-Authorization: Basic {_S}"),
    ("bearer alone", f"retrying with bearer {_S}"),
    ("x-api-key", f"x-api-key: {_S}"),
    ("x-auth-token", f"X-Auth-Token: {_S}"),
    ("dsn password", f"cannot connect to postgresql://ghsci:{_S}@127.0.0.1:5433/ghsci"),
    ("token as user", f"git fetch https://{_S}@github.com/org/repo.git"),
    ("url password", f"GET https://user:{_S}@example.org/feed.zip"),
    ("oauth code", f'"GET /api/v1/auth/callback?code={_S}&state=abc HTTP/1.1" 302'),
    ("path token", f'"GET /api/v1/x?access_token={_S} HTTP/1.1" 200'),
    ("signed url", f"fetch https://b.s3.amazonaws.com/f.zip?X-Amz-Signature={_S}"),
    ("secret_key", f"auth.secret_key={_S}"),
    ("encryption keys", f"totp_encryption_keys={_S}"),
    ("private key name", f"private_key: {_S}"),
    ("client secret", f"client_secret={_S}"),
    ("session key", f"session_key = '{_S}'"),
    ("password quoted", f'password: "{_S}"'),
    ("jwt", f"saw {_JWT} in a header"),
    ("github token", f"ghp_{_S}{_S[:16]}"),
    ("app token", f"ghsci_pat_{_S}"),
    ("aws key id", "AKIAZQ81XW0PLM3VTT9R"),
    (
        "private key block",
        f"-----BEGIN OPENSSH PRIVATE KEY-----\n{_S}\n-----END OPENSSH PRIVATE KEY-----",
    ),
]

# The secret each case must not leave readable, where it is not _S.
_HIDDEN = {"aws key id": "ZQ81XW0PLM3VTT9R", "jwt": _S}

READABLE = [
    "cache_key=abc123",
    "attribute_key=walkability",
    "artifact_key=network-1",
    "idempotency_key=018f0c1f-7b2c-7c5e-8aaa-1d2c3a4b5c6d",
    "phase_key=indicators",
    "error_code=gtfs_no_stops_in_area",
    "the bearer of this report",
    "basic usage of the API",
    "exit code 42",
    "GHS-POP E2025 R2023A (ghs_pop_e2025)",
    "https://example.org/feeds/gtfs.zip",
]


def _hidden(name: str) -> str:
    return _HIDDEN.get(name, _S)


@pytest.mark.parametrize(("name", "text"), CORPUS, ids=[n for n, _ in CORPUS])
def test_stored_runs_never_hold_the_secret(
    tmp_path: Path, name: str, text: str
) -> None:
    redactor = Redactor(tmp_path)
    assert _hidden(name) not in redactor.text(text)
    stored = redactor.json_value({"message": text, "context": {"detail": [text]}})
    assert _hidden(name) not in repr(stored)


@pytest.mark.parametrize(("name", "text"), CORPUS, ids=[n for n, _ in CORPUS])
def test_redaction_is_stable(name: str, text: str) -> None:
    """Redacting twice changes nothing more: the log filter may meet text the
    Redactor already stored."""
    once = redact_secrets(text)
    assert redact_secrets(once) == once


@pytest.mark.parametrize("text", READABLE)
def test_identifiers_that_look_like_secrets_stay_readable(text: str) -> None:
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    "name",
    ["secret_key", "totp_encryption_keys", "private_key", "signing_key", "x-api-key"],
)
def test_a_key_named_for_a_secret_is_redacted_in_json(
    tmp_path: Path, name: str
) -> None:
    assert Redactor(tmp_path).json_value({name: "SEKRIT"}) == {name: "[redacted]"}


@pytest.fixture
def root_logging() -> Iterator[None]:
    """configure_logging replaces the root handler; put the test runner's back."""
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        yield
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_the_apps_log_never_holds_the_secret(
    fmt: str, root_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging(
        SimpleNamespace(logging=SimpleNamespace(format=fmt, level="INFO"))
    )
    log = logging.getLogger("ghsci.test_secret_corpus")
    for _, text in CORPUS:
        log.warning(text)
        log.warning("while fetching: %s", text)
        log.warning("context %s", {"detail": text})
        try:
            raise RuntimeError(text)
        except RuntimeError:
            log.exception("failed")
    out = capsys.readouterr().err
    assert out.count("failed") == len(CORPUS)
    for name, _ in CORPUS:
        assert _hidden(name) not in out, name


def test_uvicorns_access_log_never_holds_the_secret(root_logging: None) -> None:
    """uvicorn's own handlers, as its default LOGGING_CONFIG sets them up before
    the app starts: the filter is added to them, and the access formatter still
    gets the arguments it unpacks."""
    from uvicorn.logging import AccessFormatter

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s')
    )
    access = logging.getLogger("uvicorn.access")
    saved = (access.handlers[:], access.propagate)
    access.handlers[:] = [handler]
    access.propagate = False
    try:
        configure_logging(
            SimpleNamespace(logging=SimpleNamespace(format="json", level="INFO"))
        )
        access.info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:5000",
            "GET",
            f"/api/v1/auth/callback?code={_S}&state=abc",
            "1.1",
            302,
        )
    finally:
        access.handlers[:], access.propagate = saved
    line = stream.getvalue()
    assert "/api/v1/auth/callback?code=[redacted]" in line
    assert _S not in line
    # The access formatter still read every argument it unpacks.
    assert line.rstrip().endswith("302 Found")
