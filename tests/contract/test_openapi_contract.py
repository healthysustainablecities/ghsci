import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

CONTRACT_PATHS = {
    "/api/v1/status": ("get", "200"),
    "/api/v1/settings": ("get", "200"),
    "/api/v1/projects": ("get", "200"),
    "/api/v1/projects/active": ("get", "200"),
    "/api/v1/indicators": ("get", "200"),
    "/api/v1/indicators/{indicator_id}/schema": ("get", "200"),
    "/api/v1/jobs": ("get", "200"),
    "/api/v1/results": ("get", "200"),
    "/api/v1/tiles/_selfcheck": ("get", "200"),
}


def _get_response_schema(openapi: dict, path: str, method: str, status: str) -> dict:
    op = openapi["paths"][path][method]
    resp = op["responses"][status]
    content = resp.get("content", {})
    schema = content.get("application/json", {}).get("schema")
    if schema is None:
        raise AssertionError(f"No JSON schema for {method.upper()} {path} {status}")
    return schema


def _normalize_schema(schema):
    if isinstance(schema, dict):
        out = {}
        for k, v in schema.items():
            if k == "$ref" and isinstance(v, str) and v.startswith("#"):
                out[k] = f"openapi.json{v}"
            else:
                out[k] = _normalize_schema(v)
        return out
    if isinstance(schema, list):
        return [_normalize_schema(item) for item in schema]
    return schema


@pytest.mark.contract
def test_openapi_contract_minimal(client, clear_active_project):
    openapi = client.get("/openapi.json").json()

    # Ensure target paths exist
    for path in CONTRACT_PATHS:
        assert path in openapi.get("paths", {})

    registry = Registry().with_resource(
        "openapi.json",
        Resource.from_contents(openapi, default_specification=DRAFT202012),
    )

    for path, (method, status) in CONTRACT_PATHS.items():
        request_path = path
        if "{indicator_id}" in request_path:
            list_resp = client.get("/api/v1/indicators")
            assert list_resp.status_code == 200
            indicators = list_resp.json()
            if not indicators:
                pytest.skip("No indicators available for schema contract test")
            request_path = request_path.replace("{indicator_id}", indicators[0]["id"])

        resp = client.request(method.upper(), request_path)
        assert str(resp.status_code) == status
        schema = _get_response_schema(openapi, path, method, status)
        schema_with_base = _normalize_schema(schema)
        schema_with_base = {"$id": "schema.json", **schema_with_base}
        validator = jsonschema.Draft202012Validator(schema_with_base, registry=registry)
        validator.validate(resp.json())
