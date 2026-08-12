"""Tier 5 — the audit trail records who did what, and never a secret (§9.2).

This is the test that makes a single audit emitter worth having. It drives a
complete real flow — bootstrap, invite probe, accept, TOTP enrollment and
verification, a failed login, logout — with logging captured, then asserts two
things about **every record emitted by anything**, not just by the audit
logger:

1. the events an operator needs are present, with actor and outcome;
2. no password, raw session id, invite token, TOTP secret or recovery code
   appears anywhere in the captured output.

The second claim is the load-bearing one, and it deliberately scans the whole
log rather than the audit records alone: a secret leaked by an exception
traceback or a debug line is just as exposed as one leaked by an audit field,
and the archive it lands in is the same file.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path

import pyotp
import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from tests._support.auth_http import DEFAULT_PASSWORD, accept_invite

pytestmark = pytest.mark.e2e


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    yield TestClient(build_documentation_app(tmp_path))


def _audit_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [
        record.audit  # type: ignore[attr-defined]
        for record in caplog.records
        if record.name == "ghsci.auth.audit" and hasattr(record, "audit")
    ]


def _all_text(caplog: pytest.LogCaptureFixture) -> str:
    """Everything a log handler could write: message, args, and any structured
    payload — a secret smuggled into ``extra`` never reaches ``getMessage()``."""

    chunks = []
    for record in caplog.records:
        chunks.append(record.getMessage())
        for key, value in record.__dict__.items():
            if key in ("msg", "args", "message"):
                continue
            if isinstance(value, (str, dict, list)):
                chunks.append(json.dumps(value, default=str))
    return "\n".join(chunks)


def test_the_flow_is_audited_and_leaks_nothing(
    client: TestClient,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(tmp_path))
    assert bootstrap_main(["--email", "boss@x.it"]) == 0
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", capsys.readouterr().out)
    assert match
    token = match.group(1)

    with caplog.at_level(logging.DEBUG):
        client.post("/api/v1/auth/invites/probe", json={"token": token})
        accept_invite(client, token)

        enrolled = client.post("/api/v1/auth/totp/enroll", json={})
        assert enrolled.status_code == 200
        body = enrolled.json()
        secret = pyotp.parse_uri(body["provisioning_uri"]).secret
        assert secret is not None
        recovery_codes = list(body["recovery_codes"])
        client.post("/api/v1/auth/totp/verify", json={"code": pyotp.TOTP(secret).now()})

        # A failure, so the "denied" half of the trail is exercised too.
        client.post(
            "/api/v1/auth/login",
            json={"email": "boss@x.it", "password": "wrong-but-long-enough-here"},
        )
        client.post("/api/v1/auth/logout")

    events = _audit_events(caplog)
    names = [event["event"] for event in events]
    assert "auth.invite.accept" in names
    assert "auth.totp.enroll" in names
    assert "auth.totp.verify" in names
    assert "auth.login" in names
    assert "auth.logout" in names

    failed = [
        event
        for event in events
        if event["event"] == "auth.login" and event["outcome"] == "failure"
    ]
    assert failed, "a rejected login must be auditable"

    # Every successful event names its actor — an audit trail that cannot say
    # who acted answers no question anyone actually asks.
    for event in events:
        if event["outcome"] == "success" and event["event"] != "auth.oauth.callback":
            assert event.get("actor_id"), event

    text = _all_text(caplog)
    forbidden = [
        ("password", DEFAULT_PASSWORD),
        ("invite token", token),
        ("TOTP secret", secret),
        *[("recovery code", code) for code in recovery_codes],
    ]
    for label, value in forbidden:
        assert value not in text, f"{label} leaked into the logs"

    # The session cookie's raw value: what an attacker with log access would
    # replay directly.
    session_cookie = client.cookies.get("ghsci_session")
    if session_cookie:
        assert session_cookie not in text, "raw session id leaked into the logs"


def test_audit_drops_fields_it_was_not_taught(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The allow-list is the mechanism, so prove it is one.

    A caller that grows a new keyword must add it to ``_ALLOWED_FIELDS``
    deliberately — which is the review point where "should this be in the audit
    trail?" gets asked. Silently passing it through is how a token ends up in
    an archive.
    """

    from ghsci.auth.audit import audit

    with caplog.at_level(logging.INFO):
        audit("auth.login", actor_id="u1", password="hunter2-and-then-some")  # type: ignore[call-arg]

    payload = _audit_events(caplog)[0]
    assert payload["actor_id"] == "u1"
    assert "password" not in payload
    assert "hunter2-and-then-some" not in _all_text(caplog)


def test_delivery_reaches_the_record_it_was_always_meant_to(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`deliver_invite` has always passed `delivery=`, and the allow-list has
    always dropped it — so the one field distinguishing "emailed" from "the
    administrator must send this themselves" never reached an archive, while a
    comment above the call claimed it did.

    Both halves are asserted, because `outcome` alone cannot carry it: a
    `manual` deployment sending nothing is a SUCCESS that sent no mail.
    """

    from ghsci.auth.audit import audit

    with caplog.at_level(logging.INFO):
        audit("admin.invite.deliver", outcome="success", delivery="manual")

    payload = _audit_events(caplog)[0]
    assert payload["outcome"] == "success"
    assert payload["delivery"] == "manual"
