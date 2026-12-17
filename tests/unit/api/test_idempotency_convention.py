"""One idempotency convention across the API (api/idempotency.py).

Pins the two key grammars and — via the OpenAPI document — that every
idempotent surface takes the key as the ``Idempotency-Key`` HEADER, so a new
surface (or a regression on an existing one) that reintroduces a body-field
dialect fails here by name.
"""

from __future__ import annotations

import pytest

from ghsci.api.errors import InvalidIdempotencyKeyError
from ghsci.api.idempotency import (
    require_idempotency_key,
    validate_uuid_idempotency_key,
)

pytestmark = pytest.mark.unit


def test_uuid_grammar_accepts_v4_and_v7_only() -> None:
    validate_uuid_idempotency_key(None)  # opt-in surface: absent is fine
    validate_uuid_idempotency_key("017f22e2-79b0-7cc3-98c4-dc0c0c07398f")  # v7
    validate_uuid_idempotency_key("9b2ff2ce-6c0d-4f0b-8f4d-1a2b3c4d5e6f")  # v4

    for bad in (
        "",
        "   ",
        "1",
        "retry",
        "not-a-uuid",
        "018f0c1f7b2c7c5e8aaa1d2c3a4b5c6d",  # no hyphens: not the canonical form
        "zzzzzzzz-7b2c-7c5e-8aaa-1d2c3a4b5c6d",  # right shape, not hex
        # v1: derived from time+MAC — inputs a caller may well repeat.
        "8c important-nope",
        "2c5ea4c0-4067-11e9-8bad-9b1deb4d3b7d",
    ):
        with pytest.raises(InvalidIdempotencyKeyError):
            validate_uuid_idempotency_key(bad)


def test_derived_grammar_requires_presence_and_visible_ascii() -> None:
    # The pattern the clients actually send: operation-derived, stable.
    assert (
        require_idempotency_key("admin-transfer:p1:u-bob") == "admin-transfer:p1:u-bob"
    )
    assert require_idempotency_key("key-0001-abcd") == "key-0001-abcd"

    for bad in (None, "", "short", "x" * 201, "has space", "ctrl\x01char"):
        with pytest.raises(InvalidIdempotencyKeyError):
            require_idempotency_key(bad)


def test_every_idempotent_surface_takes_the_header_not_a_body_field() -> None:
    """Every surface takes the header, and documents the 422 for a key reused
    with a different request (draft-ietf-httpapi-idempotency-key-header §2.7:
    well-formed but cannot be processed, so not the 409 the draft keeps for a
    request still in flight)."""
    from ghsci.api.docs_app import build_documentation_app
    from ghsci.api.errors import IdempotencyKeyConflictError

    assert IdempotencyKeyConflictError.http_status == 422
    spec = build_documentation_app().openapi()
    surfaces = {
        "/api/v1/projects/{project_id}/workflow-runs": "post",
        "/api/v1/templates/{template_id}/instantiate": "post",
        "/api/v1/admin/projects/{project_id}/transfer": "post",
    }
    for path, method in surfaces.items():
        operation = spec["paths"][path][method]
        assert "422" in operation["responses"], path
        header_names = {
            p["name"]
            for p in operation.get("parameters", [])
            if p.get("in") == "header"
        }
        assert "Idempotency-Key" in header_names, f"{path} lost the header"
        body_schema = (
            operation.get("requestBody", {})
            .get("content", {})
            .get("application/json", {})
            .get("schema", {})
        )
        ref = body_schema.get("$ref", "")
        properties: dict = {}
        if ref:
            component = spec["components"]["schemas"][ref.rsplit("/", 1)[-1]]
            properties = component.get("properties", {})
        assert "idempotency_key" not in properties, (
            f"{path} reintroduced a body-field idempotency dialect"
        )
