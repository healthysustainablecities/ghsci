"""Tier 2 — HEAD, conditional GET and ``Allow`` as RFC 9110 defines them.

Three defects, each pinned over the canonical documentation app:

- **HEAD answered 404.** FastAPI's ``APIRoute`` takes only the methods it is
  declared with, so a HEAD request matched no route but the ``/api`` catch-all
  and was told the resource does not exist. HEAD must answer what GET answers,
  with the same headers and no body (§9.3.2), on every GET route.
- **``If-None-Match`` matched one exact string.** The field is ``*`` or a list
  of entity tags, compared weakly (§13.1.2): a browser revalidating with
  ``W/"…"``, or a cache sending several tags, got the whole body again.
- **A 405 did not list HEAD** among the methods a path takes (§15.5.6).
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from ghsci.api.docs_app import build_documentation_app
from ghsci.api.etag import etag_matches, etagged_json

pytestmark = pytest.mark.unit

#: Opens the global database, which this tier may not have; its HEAD is the same
#: code path as every other route's.
_NEEDS_A_DATABASE = frozenset({"/api/v1/ready"})

_SAMPLE_PATH_VALUES = {
    "project_id": "0198c0de-7a6b-7c1e-9f3a-2b4c6d8e0f12",
    "z": "1",
    "x": "0",
    "y": "0",
}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    return TestClient(build_documentation_app(tmp_path_factory.mktemp("http")))


def _get_paths(client: TestClient) -> list[str]:
    spec: dict[str, Any] = client.get("/openapi.json").json()
    paths = []
    for template, methods in spec["paths"].items():
        if "get" not in methods or template in _NEEDS_A_DATABASE:
            continue
        paths.append(
            re.sub(
                r"\{(\w+)\}",
                lambda m: _SAMPLE_PATH_VALUES.get(m.group(1), "sample"),
                template,
            )
        )
    return paths


def test_head_answers_what_get_answers_on_every_get_route(client: TestClient) -> None:
    """Without a session, so each route answers from its front door: the
    public ones for real, the protected ones with their 401."""
    paths = _get_paths(client)
    assert len(paths) > 40
    mismatched = []
    for path in paths:
        get = client.get(path, follow_redirects=False)
        head = client.head(path, follow_redirects=False)
        same = (
            head.status_code == get.status_code
            and head.headers.get("content-type") == get.headers.get("content-type")
            and head.content == b""
        )
        if not same:
            mismatched.append(f"{path}: GET {get.status_code}, HEAD {head.status_code}")
    assert not mismatched, "\n".join(mismatched)


@pytest.mark.parametrize("path", ["/api/v1/templates", "/openapi.json"])
def test_head_carries_the_headers_get_sends(client: TestClient, path: str) -> None:
    get = client.get(path)
    head = client.head(path)
    assert head.status_code == 200
    assert head.content == b""
    for name in ("content-type",):
        assert head.headers[name] == get.headers[name], name
    for name in ("etag", "cache-control", "content-encoding", "vary"):
        assert head.headers.get(name) == get.headers.get(name), name
    if path == "/api/v1/templates":
        assert get.headers["etag"]
        assert get.headers["cache-control"]
    if path == "/openapi.json":
        assert get.headers["content-encoding"] == "gzip"


def test_a_405_lists_head_beside_get(client: TestClient) -> None:
    response = client.delete("/api/v1/health")
    assert response.status_code == 405
    assert [m.strip() for m in response.headers["allow"].split(",")] == ["GET", "HEAD"]


def test_a_405_without_get_lists_no_head(client: TestClient) -> None:
    response = client.put("/api/v1/auth/login")
    assert response.status_code == 405
    assert response.headers["allow"] == "POST"


# --- If-None-Match ---------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "matches"),
    [
        ('"abc"', True),
        ('W/"abc"', True),  # weak comparison: the W/ prefix does not matter
        ('"x", "abc"', True),  # a list
        ('"x",W/"abc" , "y"', True),
        (' , "abc",', True),  # empty list elements are allowed (#rule)
        ('"a,b", "abc"', True),  # a comma inside a tag is part of the tag
        ("*", True),
        ('"abcd"', False),
        ('"x", "y"', False),
        ('"a,b"', False),
        ("abc", False),  # not an entity tag
        ('"abc', False),  # unterminated
        ("", False),
    ],
)
def test_if_none_match_is_a_list_compared_weakly(field: str, matches: bool) -> None:
    assert etag_matches(field, '"abc"') is matches
    assert etag_matches(field, 'W/"abc"') is matches


def test_an_absent_field_matches_nothing() -> None:
    assert etag_matches(None, '"abc"') is False


def _request(if_none_match: str | None) -> Request:
    headers = (
        [] if if_none_match is None else [(b"if-none-match", if_none_match.encode())]
    )
    return Request({"type": "http", "method": "GET", "headers": headers})


@pytest.mark.parametrize("form", ["{tag}", "W/{tag}", '"other", {tag}', "*"])
def test_a_json_read_answers_304_for_any_matching_form(form: str) -> None:
    payload = {"items": [1, 2, 3]}
    first = etagged_json(payload, _request(None), cache_control="no-cache")
    tag = first.headers["etag"]

    again = etagged_json(
        payload, _request(form.format(tag=tag)), cache_control="no-cache"
    )

    assert again.status_code == 304
    assert again.body == b""
    assert again.headers["etag"] == tag


def test_a_json_read_answers_200_when_no_tag_matches() -> None:
    payload = {"items": [1, 2, 3]}
    response = etagged_json(payload, _request('"stale"'), cache_control="no-cache")
    assert response.status_code == 200


def test_the_template_catalog_revalidates_a_list_of_tags(client: TestClient) -> None:
    tag = client.get("/api/v1/templates").headers["etag"]
    response = client.get(
        "/api/v1/templates", headers={"If-None-Match": f'"elsewhere", {tag}'}
    )
    assert response.status_code == 304


def test_a_template_preview_revalidates(client: TestClient) -> None:
    """It sends a strong ETag and used to ignore ``If-None-Match`` altogether."""
    previews = (
        f"/api/v1/templates/{template['id']}/preview.svg"
        for template in client.get("/api/v1/templates").json()
    )
    path, first = next(
        (path, response)
        for path in previews
        if (response := client.get(path)).status_code == 200
    )

    again = client.get(path, headers={"If-None-Match": first.headers["etag"]})

    assert again.status_code == 304
    assert again.headers["etag"] == first.headers["etag"]
    assert again.content == b""


def test_head_revalidates_like_get(client: TestClient) -> None:
    tag = client.get("/api/v1/templates").headers["etag"]
    response = client.head("/api/v1/templates", headers={"If-None-Match": tag})
    assert response.status_code == 304
