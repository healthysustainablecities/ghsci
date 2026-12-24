"""Shared secret, empty-env, and retired-setting helpers for deployment config."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated, Any

from pydantic import PlainSerializer, SecretStr, SerializationInfo

_log = logging.getLogger("ghsci.settings")


def _serialize_secret(value: SecretStr, info: SerializationInfo) -> str:
    """Masked everywhere, except for one explicit, opt-in transport.

    ``SecretStr`` exists so logs, ``repr`` and API dumps can never leak a
    credential — but the subprocess worker is handed this SAME config as JSON
    (``WorkerJob.deployment_json``) and must receive the real values: a masked
    DSN reaches libpq verbatim and dies with ``missing "=" after
    "**********"``. Only a dump that explicitly passes
    ``context={"reveal_secrets": True}`` gets the real value; every other
    serialization stays masked, same as before.
    """
    if info.context is not None and info.context.get("reveal_secrets"):
        return value.get_secret_value()
    return str(value)


def _empty_str_to_none(value: Any) -> Any:
    """Coerce empty ``KEY=`` env strings to ``None`` for optional fields."""
    return None if value == "" else value


#: A SecretStr that an explicitly opted-in dump (the worker transport) can
#: serialize with its real value. Use ONLY for secrets a computation worker
#: genuinely needs (DB DSNs, upstream imagery/GTFS API keys). API-only secrets
#: (session HMAC keys, TOTP rings, OAuth secrets, SMTP passwords, link-key
#: rings) use plain ``SecretStr`` so they are never serialized into worker jobs.
# when_used="json": python-mode dumps must keep returning the SecretStr
# OBJECT (callers like the admin test fixture re-validate that dump), and
# repr/str never go through serializers anyway. Only JSON dumps — logs,
# API surfaces, and the one opted-in worker transport — hit the hook.
TransportableSecret = Annotated[
    SecretStr, PlainSerializer(_serialize_secret, when_used="json")
]


#: Settings this project itself removed, dropped on read instead of refused:
#: `extra="forbid"` is right for a typo, wrong for a stale `.env` key we
#: retired (the SEED_BUILTIN_EXAMPLES removal crash-looped a deploy 113 times).
#: Retire a setting = add it here in the same commit; entries are permanent.
_RETIRED_SETTINGS: dict[str, frozenset[str]] = {
    "executor": frozenset(
        {
            "seed_builtin_examples",
            # The street network has one builder, so nothing chooses between two.
            "network_backend_canary_percent",
            "network_backend_canary_salt",
            "network_backend_rollout_mode",
            "legacy_fold_engine",
            # Declared limits nothing ever enforced — the same hazard the
            # body_size_limit_mb fix closed: a knob that reads as a bound
            # and bounds nothing.
            "io_concurrency",
            "apply_concurrency_per_project",
        }
    ),
    "server": frozenset(
        {
            # The bind address is uvicorn's --host/--port; these were
            # documented as inert, which is what retirement is for.
            "host",
            "port",
            # Unenforced timeouts (uvicorn is launched by CLI, no flag is
            # derived from these).
            "timeout_keep_alive_s",
            "timeout_graceful_shutdown_s",
            "request_timeout_default_s",
        }
    ),
    "lineage": frozenset(
        {
            # Per-task emission was never implemented; the HTTP transport
            # (which endpoint_url would configure) is a reserved v1.x slice
            # that raises at startup.
            "emit_per_task",
            "endpoint_url",
        }
    ),
}


def _drop_retired(section: str, data: Any) -> Any:
    """Strip retired keys before validation, saying so once per key.

    A warning rather than silence: the line is dead weight in their `.env` and
    they should remove it — but on their schedule, not in the middle of a
    deploy.
    """

    retired = _RETIRED_SETTINGS.get(section, frozenset())
    if not retired or not isinstance(data, dict):
        return data
    present = retired.intersection(data)
    if not present:
        return data
    for key in sorted(present):
        _log.warning(
            "ignoring retired setting %s.%s — it no longer does anything and "
            "can be deleted from the environment",
            section,
            key,
        )
    return {key: value for key, value in data.items() if key not in present}


def _named(*fields: tuple[str, object], keep: Callable[[object], bool]) -> list[str]:
    """The names of the fields matching ``keep``, sorted.

    Empty when none match, so a caller can branch on it directly. Shared by the
    two halves of ``MailSettings._validate_smtp``, which ask opposite questions
    of the same shape of data — one about what is set under a mode that sends
    nothing, one about what is missing under the mode that does.

    A list rather than a joined string: one caller has a field it must append
    for a reason no predicate over a value can express.
    """

    return sorted(name for name, value in fields if keep(value))
