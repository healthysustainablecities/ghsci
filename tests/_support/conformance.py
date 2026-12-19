"""The checks every Schemathesis run in this suite applies to an answer.

Shared by ``test_contract_conformance`` (one request per case) and
``test_paging_conformance`` (the state machine that follows ``next`` links).
"""

from __future__ import annotations

from typing import Any

import schemathesis
from schemathesis.checks import CheckContext
from schemathesis.specs.openapi.checks import (
    content_type_conformance,
    response_headers_conformance,
    response_schema_conformance,
    skips_on_unexpected_http_status,
)


class UndocumentedStatus(AssertionError):
    """The app answered a status its operation does not list."""


@skips_on_unexpected_http_status
def status_is_listed(
    ctx: CheckContext, response: schemathesis.Response, case: schemathesis.Case
) -> bool | None:
    """Schemathesis's own status check passes anything once ``default`` exists;
    this one asks for the status by name. Skipped, as the built-in checks are,
    for the probes that send a method or shape no operation declares: their
    405 belongs to the path, not to the operation. A 500 gets no pass either:
    ``checks=`` replaces Schemathesis's defaults, so its server-error check
    never runs, and a 500 the app sends on purpose must be documented."""
    listed = {code for code in case.operation.responses.status_codes if code.isdigit()}
    if str(response.status_code) in listed:
        return None
    raise UndocumentedStatus(
        f"{case.operation.label} answered {response.status_code}; "
        f"it documents {sorted(listed)}"
    )


CHECKS: list[Any] = [
    status_is_listed,
    content_type_conformance,
    response_headers_conformance,
    response_schema_conformance,
]
