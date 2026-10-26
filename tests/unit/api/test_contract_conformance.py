"""Tier 2 — the running app answers only what its contract documents.

Schemathesis reads the hermetic documentation app's own ``/openapi.json``,
generates valid and invalid requests for every operation, sends them to the app
in-process, and checks each answer against what that operation documents:

- the **status** is listed for the operation. An explicit entry: ``default``
  describes the body of the unexpected, it is not permission to send anything,
  so a 400 the contract calls 422 still fails here. 500 is the one status no
  operation lists, because nothing should send it on purpose;
- the **media type** is one listed for that status;
- the **headers** and **body** match what is listed for it.

The client holds no session, so this is every route's front door: the public
surface answers for real, and each protected route must refuse the way it says
it does. Requests are drawn by the suite's derandomized Hypothesis profile, so a
red run reproduces from its log.
"""

from __future__ import annotations

from typing import Any

import pytest
import schemathesis
from hypothesis import HealthCheck, settings

from ghsci.api.docs_app import build_documentation_app
from tests._support.conformance import CHECKS

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def contract(tmp_path_factory: pytest.TempPathFactory) -> Any:
    app = build_documentation_app(tmp_path_factory.mktemp("conformance"))
    return schemathesis.openapi.from_asgi("/openapi.json", app)


schema = schemathesis.pytest.from_fixture("contract")


@schema.parametrize()
@settings(
    max_examples=12,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
def test_every_answer_is_one_the_contract_documents(case: schemathesis.Case) -> None:
    case.call_and_validate(checks=CHECKS)
