"""The shared Schemathesis checks fail an answer the contract does not list.

``checks=`` replaces Schemathesis's defaults, so nothing else catches a 500
that a handler sends on purpose: this pins that ``CHECKS`` does.
"""

from __future__ import annotations

import pytest
import schemathesis
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from schemathesis.errors import FailureGroup

from tests._support.conformance import CHECKS

pytestmark = pytest.mark.unit


def test_a_deliberate_500_fails_the_checks() -> None:
    app = FastAPI()

    @app.get("/thing", responses={200: {"description": "ok"}})
    def thing() -> JSONResponse:
        return JSONResponse({"title": "boom", "status": 500}, status_code=500)

    case = schemathesis.openapi.from_asgi("/openapi.json", app)["/thing"]["GET"].Case()
    with pytest.raises(FailureGroup, match="answered 500"):
        case.call_and_validate(checks=CHECKS)
