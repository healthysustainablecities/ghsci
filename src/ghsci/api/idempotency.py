"""The API's single idempotency-key convention.

One transport for every surface that accepts a key: the ``Idempotency-Key``
request header (draft-ietf-httpapi-idempotency-key-header), never a body
field. One conflict error (``errors.IdempotencyKeyConflictError``, 422
``idempotency_key_conflict``). Enforcement — the replay lookup and the
fingerprint comparison — deliberately stays in each surface's storage layer,
where the transaction is.

Two key grammars, and the difference is a documented decision, not drift:

- **Workflow runs** take an optional key and require UUIDv4/v7
  (:func:`validate_uuid_idempotency_key`): the header exists to absorb an
  accidental double-submit, so the value must be one a client cannot collide
  on by construction.
- **Template instantiation and ownership transfers** take a required key of
  8-200 visible ASCII characters (:func:`require_idempotency_key`): these
  operations are durable and resumable, and their clients deliberately DERIVE
  the key from the operation's identity (``admin-transfer:<project>:<dst>``)
  so a retry after a timeout — or a page reload — resumes the SAME operation.
  Forcing UUIDs here would trade that resumability for ideology (the client
  would need its own storage just to remember the key it made up).
"""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import Header

from ghsci.api.errors import InvalidIdempotencyKeyError

IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"

#: The ``Idempotency-Key`` request header as a route parameter type. Optional at
#: the HTTP layer: each route decides what a missing key means (validated here,
#: never a framework 422).
IdempotencyKeyHeader = Annotated[str | None, Header(alias=IDEMPOTENCY_KEY_HEADER)]

# UUIDv4 or v7, per the recommendation in
# draft-ietf-httpapi-idempotency-key-header. Deliberately narrower than "any
# UUID": the point of the header is a value a client cannot accidentally
# collide on, and v1/v3/v5 are derived from inputs a caller may well repeat.
_UUID_KEY_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[47][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

# Derived keys: bounded, visible ASCII only. A header value with control
# characters or exotic bytes is nothing a legitimate client produces, and it
# would otherwise flow verbatim into storage rows and problem documents.
_DERIVED_KEY_RE = re.compile(r"^[\x21-\x7e]{8,200}$")


def validate_uuid_idempotency_key(value: str | None) -> None:
    """Refuse a key that cannot carry the guarantee the header promises.

    An absent header is fine — idempotency is opt-in on this surface. What is
    refused is a present but unusable one, because every way that goes wrong
    is quiet: an empty header is a *key* rather than the absence of one, so a
    client whose templated value came out blank gets its second run silently
    answered with the first workflow.
    """
    if value is None:
        return
    if not _UUID_KEY_RE.fullmatch(value):
        raise InvalidIdempotencyKeyError(
            "Idempotency-Key must be a UUIDv4 or v7 (per RFC 9562); "
            f"received {value[:64]!r}"
        )


def require_idempotency_key(value: str | None) -> str:
    """The required-key surfaces (instantiate, transfer): present and sane.

    These operations resume on replay, so a missing key is a request the
    server cannot honour safely — refused loudly rather than defaulted, since
    a server-minted key would make every retry look like a fresh request.
    """
    if value is None or not value:
        raise InvalidIdempotencyKeyError(
            f"this operation requires an {IDEMPOTENCY_KEY_HEADER} header"
        )
    if not _DERIVED_KEY_RE.fullmatch(value):
        raise InvalidIdempotencyKeyError(
            f"{IDEMPOTENCY_KEY_HEADER} must be 8-200 visible ASCII "
            f"characters; received {value[:64]!r}"
        )
    return value


__all__ = [
    "IDEMPOTENCY_KEY_HEADER",
    "IdempotencyKeyHeader",
    "require_idempotency_key",
    "validate_uuid_idempotency_key",
]
