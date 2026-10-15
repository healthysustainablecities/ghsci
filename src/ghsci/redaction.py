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

Full tracebacks are deliberately out of scope here: they stay in the durable
worker log, which is filesystem-only and never served.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

__all__ = ["Redactor"]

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
        "password",
        "refresh_token",
        "secret",
        "set-cookie",
        "token",
    }
)

# Secrets named after their service: ``transitland_api_key``,
# ``mobilitydatabase_refresh_token`` and their environment spelling
# ``GHSCI_GTFS__TRANSITLAND_API_KEY``. Matched by suffix; a bare ``_key`` is not
# one (``cache_key``, ``artifact_key`` stay readable).
_SENSITIVE_SUFFIXES = ("_api_key", "_apikey", "_token", "_secret", "_password")

_PLACEHOLDER = "[redacted]"

# ``key=value`` / ``key: value`` pairs embedded in free text (log lines, DuckDB
# error messages, exception strings). ``_`` is a word character, so the name is
# matched whole: an exact sensitive name, or any name with a sensitive suffix.
_INLINE_SECRET = re.compile(
    r"(?i)(?<![\w-])("
    + "|".join(sorted(_SENSITIVE_KEYS))
    + r"|\w*(?:"
    + "|".join(_SENSITIVE_SUFFIXES)
    + r"))(?![\w-])(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)


def _sensitive(key: str) -> bool:
    key = key.lower()
    return key in _SENSITIVE_KEYS or key.endswith(_SENSITIVE_SUFFIXES)


# Query strings on http(s) URLs. The Transitland API key travels in one, so a
# URL that reaches a log or an error message leaks it verbatim.
_URL_QUERY = re.compile(r"(?i)\b(https?://[^\s\"'<>]+?)\?[^\s\"'<>]*")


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
            redacted = _INLINE_SECRET.sub(rf"\1\2{_PLACEHOLDER}", value)
            redacted = _URL_QUERY.sub(r"\1?" + _PLACEHOLDER, redacted)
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
