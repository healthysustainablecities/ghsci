"""Tier 2 — every paged list pages the same way (17_API_DESIGN.md "Pagination").

The lists had grown three dialects: ``page_token`` / ``next_page_token`` on the
project lists, ``cursor`` / ``next_cursor`` on the administration lists, and a
``limit`` with no ceiling on the layer feed. None sent the RFC 8288 ``Link``
header the design promised, and the indicator values, the API's one long-format
read, were not paged at all. Pinned here over the published contract:

- **one cursor** — a paged operation takes ``page_token`` and answers
  ``next_page_token``; the administration lists' ``cursor`` and ``next_cursor``
  remain for one release, marked deprecated;
- **a ceiling** — every ``limit`` has a ``maximum``;
- **a next link** — a paged 200 documents the ``Link`` header and an OpenAPI
  ``next`` link that feeds ``next_page_token`` back to the same operation, which
  is what Schemathesis follows in ``test_paging_conformance``;
- **a box** — the layer feed, the one route that lists geometry, takes ``bbox``.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.api.docs_app import build_documentation_app

pytestmark = pytest.mark.unit

_PAGED = {
    "list_invites",
    "list_access_requests",
    "list_snapshots",
    "list_project_incidents",
    "list_run_incidents",
    "get_indicator_result_values",
}


@pytest.fixture(scope="module")
def spec(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return build_documentation_app(tmp_path_factory.mktemp("paging")).openapi()


def _operations(spec: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    return {
        operation["operationId"]: (path, operation)
        for path, methods in spec["paths"].items()
        for operation in methods.values()
    }


def _query(operation: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["name"]: p for p in operation.get("parameters", []) if p["in"] == "query"}


def _success(spec: dict[str, Any], operation: dict[str, Any]) -> dict[str, Any]:
    response: dict[str, Any] = operation["responses"]["200"]
    return response


def _schema(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if ref is None:
        return schema
    resolved: dict[str, Any] = spec["components"]["schemas"][ref.rsplit("/", 1)[1]]
    return resolved


def _properties(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Every property a 200 body can carry, across a union of shapes."""
    schema = _schema(spec, schema)
    properties = dict(schema.get("properties", {}))
    for member in schema.get("anyOf", []) + schema.get("oneOf", []):
        properties |= _properties(spec, member)
    return properties


def test_the_paged_operations_are_the_ones_that_take_a_page_token(
    spec: dict[str, Any],
) -> None:
    paged = {
        name
        for name, (_, operation) in _operations(spec).items()
        if "page_token" in _query(operation)
    }
    assert paged == _PAGED


def test_every_limit_has_a_ceiling(spec: dict[str, Any]) -> None:
    uncapped = [
        name
        for name, (_, operation) in _operations(spec).items()
        if "limit" in _query(operation)
        and "maximum" not in _query(operation)["limit"]["schema"]
    ]
    assert not uncapped, f"limit without a maximum: {uncapped}"


@pytest.mark.parametrize("name", sorted(_PAGED))
def test_a_paged_operation_pages_one_way(spec: dict[str, Any], name: str) -> None:
    path, operation = _operations(spec)[name]
    query = _query(operation)
    assert "maximum" in query["limit"]["schema"]

    success = _success(spec, operation)
    body = success["content"]["application/json"]["schema"]
    assert "next_page_token" in _properties(spec, body)
    assert "Link" in success["headers"]

    link = success["links"]["next"]
    assert link["operationId"] == name
    assert link["parameters"]["page_token"] == "$response.body#/next_page_token"
    for parameter in operation.get("parameters", []):
        if parameter["in"] == "path":
            expected = f"$request.path.{parameter['name']}"
            assert link["parameters"][parameter["name"]] == expected


@pytest.mark.parametrize("name", ["list_invites", "list_access_requests"])
def test_the_old_admin_cursor_stays_for_one_release_marked_deprecated(
    spec: dict[str, Any], name: str
) -> None:
    _, operation = _operations(spec)[name]
    assert _query(operation)["cursor"]["deprecated"] is True
    body = _success(spec, operation)["content"]["application/json"]["schema"]
    assert _properties(spec, body)["next_cursor"]["deprecated"] is True


def test_nothing_else_takes_a_cursor(spec: dict[str, Any]) -> None:
    takers = {
        name
        for name, (_, operation) in _operations(spec).items()
        if "cursor" in _query(operation)
    }
    assert takers == {"list_invites", "list_access_requests"}


def test_the_layer_feed_takes_an_ogc_bbox(spec: dict[str, Any]) -> None:
    _, operation = _operations(spec)["get_layer_geojson"]
    query = _query(operation)
    bbox = query["bbox"]
    assert "CRS84" in bbox["description"]
    assert "minx,miny,maxx,maxy" in bbox["description"]
    assert query["limit"]["schema"]["maximum"] == 50_000
