"""Tier 5 — the public access-request form (§4.5).

This is the only write in the API that nobody authenticates. Almost everything
asserted here is a security property rather than a convenience: one generic
answer to every outcome, a limiter that counts requests rather than failures,
and a honeypot that must not reveal itself by behaving differently.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app

_ENDPOINT = "/api/v1/auth/access-requests"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    # The hermetic enforced-mode app, so the auth surface is really mounted.
    yield TestClient(build_documentation_app(tmp_path))


def _submit(client: TestClient, **body: object):
    return client.post(_ENDPOINT, json={"email": "ada@example.org", **body})


@pytest.mark.e2e
def test_every_outcome_answers_identically(client: TestClient) -> None:
    """The response must not be an account-enumeration oracle.

    Stored, already queued, and honeypot-discarded all return the same body,
    the same status and the same headers — otherwise the difference tells a
    stranger whether an address is already known.
    """

    first = _submit(client, note="I work with the mobility team")
    duplicate = _submit(client)
    honeypot = _submit(client, company="spam corp")

    for response in (first, duplicate, honeypot):
        assert response.status_code == 202
        assert response.json() == {"status": "accepted"}
        assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.e2e
def test_requests_are_counted_not_failures(client: TestClient) -> None:
    """The limiter fires on volume alone.

    A failure-count limiter would never fire here: this form accepts everything
    it is given, so nothing ever records a failure.
    """

    seen = {
        client.post(_ENDPOINT, json={"email": f"user{i}@example.org"}).status_code
        for i in range(12)
    }

    assert 429 in seen, "a flood of ACCEPTED submissions must still be limited"


@pytest.mark.e2e
@pytest.mark.parametrize("body", [{"note": "x" * 1001}, {"role": "admin"}])
def test_an_unbounded_field_is_rejected_by_the_schema(
    client: TestClient, body: dict[str, str]
) -> None:
    """An oversized note, and a field we do not know: on an unauthenticated
    write, that is a field we have not bounded."""
    response = _submit(client, **body)

    # This repo maps request-validation failures to 400 (see errors.py).
    assert response.status_code == 400
    assert response.json()["code"] == "request_validation_failed"
