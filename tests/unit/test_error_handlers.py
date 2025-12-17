import asyncio

import pytest
from fastapi import HTTPException

from ghsci.api.server import http_exception_handler, validation_exception_handler


@pytest.mark.asyncio
async def test_http_exception_handler_codes_mapping():
    class DummyReq:
        pass

    # 404 -> NOT_FOUND
    resp = await http_exception_handler(
        DummyReq(), HTTPException(status_code=404, detail="x")
    )
    assert resp.status_code == 404
    assert resp.body
    assert b"NOT_FOUND" in resp.body

    # 400 -> BAD_REQUEST
    resp = await http_exception_handler(
        DummyReq(), HTTPException(status_code=400, detail="x")
    )
    assert b"BAD_REQUEST" in resp.body


@pytest.mark.asyncio
async def test_http_exception_handler_304_empty_body():
    class DummyReq:
        pass

    # 304 must not include a message body; ensure headers preserved
    exc = HTTPException(
        status_code=304, detail="Not Modified", headers={"ETag": '"abc"'}
    )
    resp = await http_exception_handler(DummyReq(), exc)
    assert resp.status_code == 304
    # Starlette Response exposes body attribute on StreamingResponse; ensure zero length
    body = getattr(resp, "body", b"") or b""
    assert body == b""
    # ETag header preserved
    assert resp.headers.get("etag") == '"abc"'


@pytest.mark.asyncio
async def test_validation_exception_handler_sets_code():
    class DummyReq:
        pass

    class DummyValidationError(Exception):
        pass

    # FastAPI passes RequestValidationError; we just ensure our response contains the code
    resp = await validation_exception_handler(DummyReq(), DummyValidationError())
    assert resp.status_code == 422
    assert b"VALIDATION_ERROR" in resp.body
