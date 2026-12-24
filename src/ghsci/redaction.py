"""Redaction for anything that gets persisted or served.

Redaction happens at **persistence** time, and the exporter reuses this same
object so "redacted" has exactly one tested definition rather than two that
drift. Persist-time is still the right moment now that the application HAS an
auth boundary (21_MULTI_USER.md — sessions, ownership, admin gates): the run,
task and incident surfaces are readable by every project member and by
administrators who did not run the job, incident text is exported into support
bundles and lands in logs, and none of those readers should ever see a secret
that a loader happened to echo. Auth bounds WHO reads; redaction bounds WHAT
was stored to be read.

Logs take the same definition: ``observability.RedactingFilter`` runs
:func:`redact_secrets` over every record, tracebacks included, on the app's
handler and on uvicorn's, so what reaches journald holds no credential either
(plan SEC-7).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

__all__ = ["Redactor", "redact_secrets"]

# Keys whose VALUE is a secret regardless of what the value looks like.
#
# This is why redaction has to be key-aware. Applying a text scrubber to each
# string independently cannot redact ``{"api_key": "hunter2"}`` — "hunter2"
# carries no marker identifying it as a credential, so a value-only pass sails
# straight past it.
_SENSITIVE_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "apikey",
        "authorization",
        "cookie",
        "key",
        "passphrase",
        "password",
        "proxy-authorization",
        "refresh_token",
        "secret",
        "set-cookie",
        "token",
        "x-api-key",
        "x-auth-token",
    }
)

# Secrets named after their service: ``transitland_api_key``,
# ``mobilitydatabase_refresh_token`` and their environment spelling
# ``GHSCI_GTFS__TRANSITLAND_API_KEY``. Matched by suffix.
_SENSITIVE_SUFFIXES = (
    "_api_key",
    "_apikey",
    "_token",
    "_tokens",
    "_secret",
    "_secrets",
    "_password",
    "_passphrase",
)

# A bare ``_key`` is a secret only when what comes before it names one:
# ``secret_key``, ``totp_encryption_keys``, ``private_key``. Most ``*_key`` names
# here are identifiers (``cache_key``, ``artifact_key``, ``attribute_key``,
# ``idempotency_key``), and an incident that hid them would be no use.
_SECRET_KEY_NAME = r"\w*(?:secret|private|signing|encryption|access|session|master|client|hmac|auth)_keys?"  # noqa: S105 - key names, not a key

_PLACEHOLDER = "[redacted]"

# ``key=value`` / ``key: value`` pairs embedded in free text (log lines, DuckDB
# error messages, exception strings). ``_`` is a word character, so the name is
# matched whole: an exact sensitive name, or any name with a sensitive suffix.
_INLINE_SECRET = re.compile(
    r"(?i)(?<![\w-])("
    + "|".join(re.escape(key) for key in sorted(_SENSITIVE_KEYS))
    + r"|\w*(?:"
    + "|".join(_SENSITIVE_SUFFIXES)
    + r")|"
    + _SECRET_KEY_NAME
    # An optional quote closes the name: a dict's repr and JSON quote their keys.
    # A placeholder is a whole value, so a second pass takes no bracket after it.
    + r")(?![\w-])([\"']?\s*[=:]\s*)"
    + r"(\[redacted\](?=[\s\"',)}\]]|$)|\"[^\"]*\"|'[^']*'|\S+)"
)


def _sensitive(key: str) -> bool:
    key = key.lower()
    return (
        key in _SENSITIVE_KEYS
        or key.endswith(_SENSITIVE_SUFFIXES)
        or re.fullmatch(_SECRET_KEY_NAME, key) is not None
    )


# An Authorization header's whole credential, scheme and all: the inline pattern
# above would stop at "Bearer" and leave the token after it.
_AUTH_HEADER = re.compile(
    r"(?i)(?<![\w-])((?:proxy-)?authorization\s*[=:]\s*)"
    r"(?:(?:bearer|basic|digest|token)\s+)?(\"[^\"]*\"|'[^']*'|[^\s'\"]+)"
)
# A bearer token on its own ("retrying with bearer <token>"). Twelve characters
# at least, so prose ("the bearer of this report") is left alone.
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9\-._~+/]{12,}=*")
# Credentials in a URL's userinfo: a DSN's password, a token used as the user.
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^\s/@'\"<>]+@")
# Query strings on http(s) URLs. The Transitland API key travels in one, so a
# URL that reaches a log or an error message leaks it verbatim.
_URL_QUERY = re.compile(r"(?i)\b(https?://[^\s\"'<>]+?)\?[^\s\"'<>]*")
# A query parameter that carries a credential in a path without a scheme, as
# uvicorn's access log writes it: an OAuth callback's code, a signed URL's
# signature. ``code`` is matched here only, never as a field name.
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:code|sig|signature|x-amz-signature|x-amz-credential"
    r"|x-amz-security-token|x-goog-signature|x-goog-credential)=)[^&#\s\"'<>]*"
)
# Formats that announce themselves: a JWT, GitHub's and this app's tokens, an
# AWS access key id, a PEM private key.
_TOKEN_SHAPES = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"
    r"|\bghsci_pat_[A-Za-z0-9_-]{16,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)


def redact_secrets(value: str) -> str:
    """Every credential shape in ``value`` replaced by ``[redacted]``; paths
    untouched. The one definition shared by what is stored (:class:`Redactor`)
    and what is logged (``observability.RedactingFilter``). Stable: redacting
    redacted text changes nothing more."""
    redacted = _TOKEN_SHAPES.sub(_PLACEHOLDER, value)
    redacted = _AUTH_HEADER.sub(rf"\1{_PLACEHOLDER}", redacted)
    redacted = _BEARER.sub(rf"\1{_PLACEHOLDER}", redacted)
    redacted = _USERINFO.sub(rf"\1{_PLACEHOLDER}@", redacted)
    redacted = _INLINE_SECRET.sub(rf"\1\2{_PLACEHOLDER}", redacted)
    redacted = _URL_QUERY.sub(r"\1?" + _PLACEHOLDER, redacted)
    return _QUERY_SECRET.sub(rf"\1{_PLACEHOLDER}", redacted)


class Redactor:
    """Scrubs credentials and absolute host paths out of text and JSON.

    ``data_dir`` is required because path redaction is relative to it: an
    absolute path below the data directory is rewritten to its ``data_dir``-
    relative remainder, so a message stays useful ("projects/<id>/project.duckdb")
    without disclosing the deployment's filesystem layout.
    """

    def __init__(self, data_dir: Path | str) -> None:
        self._data_dir = str(Path(data_dir).resolve())

    def text(self, value: str) -> str:
        """Redact one string. Never raises — callers are failure paths."""
        try:
            redacted = redact_secrets(value)
            return redacted.replace(self._data_dir + "/", "").replace(
                self._data_dir, "<data_dir>"
            )
        except Exception:  # noqa: BLE001 - redaction must not become the failure
            return _PLACEHOLDER

    def json_value(self, value: Any) -> Any:
        """Redact a JSON-shaped value, recursively.

        **Key-aware**: a key in ``_SENSITIVE_KEYS`` has its whole value replaced
        whatever its type, because the value itself carries no evidence that it
        is a secret. Everything else keeps its native type — ints, floats,
        booleans and ``None`` pass through untouched, so numeric diagnostic
        context (counts, durations) survives redaction as numbers rather than
        being flattened into strings.
        """
        try:
            return self._json_value(value)
        except Exception:  # noqa: BLE001 - redaction must not become the failure
            return _PLACEHOLDER

    def _json_value(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: (
                    _PLACEHOLDER
                    if isinstance(key, str) and _sensitive(key)
                    else self._json_value(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._json_value(item) for item in value]
        if isinstance(value, tuple):
            return [self._json_value(item) for item in value]
        if isinstance(value, str):
            return self.text(value)
        # int / float / bool / None — deliberately untouched.
        return value
