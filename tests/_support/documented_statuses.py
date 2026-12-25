"""Every answer a test sees must be one ``openapi.json`` lists for its route.

``watch_documented_statuses`` fails the test that made the request, so an
undocumented status is reported where it happens.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

_ROOT = Path(__file__).resolve().parents[2]

#: Statuses no route declares: a crash a test provokes, and the body-size middleware.
_ANY_ROUTE = {413, 500}
#: Refusals of a bearer token by a route that takes none.
_TOKEN_REFUSED = {400, 403}
#: Answers only a differently wired app gives: no accounts, or no access policy.
_OTHER_WIRING = {
    ("GET", "/api/v1/auth/tokens", 404),
    ("GET", "/api/v1/health", 403),
}


@cache
def _routes() -> list[tuple[re.Pattern[str], str, dict[str, Any]]]:
    paths = json.loads((_ROOT / "openapi.json").read_text())["paths"]
    # Literal segments before parameters, as the router matches them.
    ordered = sorted(paths, key=lambda path: (path.count("{"), -len(path)))
    return [
        (re.compile(re.sub(r"\{[^}]+\}", "[^/]+", path)), path, paths[path])
        for path in ordered
    ]


def undocumented(method: str, path: str, status: int, *, token: bool) -> str | None:
    """What is wrong with this answer, or None."""
    if status in _ANY_ROUTE or (token and status in _TOKEN_REFUSED):
        return None
    for pattern, template, operations in _routes():
        if not pattern.fullmatch(path):
            continue
        operation = operations.get(method.lower())
        if operation is None or str(status) in operation["responses"]:
            return None
        if (method, template, status) in _OTHER_WIRING:
            return None
        return (
            f"{method} {template} answered {status}, which openapi.json does not "
            "list: declare it on the route, then run `make generate-api`"
        )
    return None


@pytest.fixture(autouse=True)
def watch_documented_statuses(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    seen: list[str] = []
    send = TestClient.request

    def request(self: TestClient, *args: Any, **kwargs: Any) -> Any:
        response = send(self, *args, **kwargs)
        # The first answer, not the page a redirect ended on.
        first = response.history[0] if response.history else response
        problem = undocumented(
            first.request.method,
            first.request.url.path,
            first.status_code,
            token=first.request.headers.get("authorization", "").startswith("Bearer "),
        )
        if problem:
            seen.append(problem)
        return response

    monkeypatch.setattr(TestClient, "request", request)
    yield
    assert not seen, "\n".join(sorted(set(seen)))
