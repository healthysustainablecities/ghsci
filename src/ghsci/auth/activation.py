"""The activation latch — startup invariants over the sentinel (§4.0).

Two markers, filesystem authoritative: an external sentinel outside
``data_dir``/resets/backups, plus a mirrored ``auth_meta`` row for
diagnostics. This module owns the **symmetric startup check** every mode
runs; the command that *writes* the sentinel (``python -m
ghsci.auth.activate``) ships in phase 6 and is the only writer.

| Configured mode | Sentinel absent | Sentinel present |
|-----------------|-----------------|------------------|
| ``disabled``    | start           | **refuse**       |
| ``bootstrap``   | start           | **refuse**       |
| ``enforced``    | **refuse**      | start            |

The symmetry is the point: an operator cannot reach enforcement by editing
an env var (skipping the cutover validations), and cannot fall back to
pre-auth semantics after real multi-user data exists (exposing every
project). Recovering from either refusal is the documented break-glass
procedure, not a config edit.
"""

from __future__ import annotations

import sys
from pathlib import Path

from ghsci.settings.deployment import AuthSettings
from ghsci.storage.interfaces.identity import META_ACTIVATION, IdentityRepository

#: The value stored in the sentinel file and mirrored into ``auth_meta``.
SENTINEL_CONTENT = "ghsci-auth-enforced\n"


class ActivationStateError(RuntimeError):
    """Startup refused: the configured mode contradicts the activation
    marker. The message is the operator's runbook pointer."""


def sentinel_present(settings: AuthSettings) -> bool:
    return Path(settings.sentinel_path).is_file()


def check_startup_invariants(settings: AuthSettings) -> None:
    """The six-combination table above. Call before serving anything."""

    present = sentinel_present(settings)
    if settings.mode in ("disabled", "bootstrap") and present:
        raise ActivationStateError(
            f"GHSCI_AUTH__MODE={settings.mode!r} but the activation sentinel "
            f"{settings.sentinel_path} exists: this deployment completed its "
            "multi-user cutover and must not start with pre-auth semantics. "
            "Set GHSCI_AUTH__MODE=enforced, or follow the documented "
            "break-glass procedure (docs/DEPLOY.md) if you are deliberately "
            "reversing the cutover offline."
        )
    if settings.mode == "enforced" and not present:
        raise ActivationStateError(
            "GHSCI_AUTH__MODE=enforced but the activation sentinel "
            f"{settings.sentinel_path} does not exist: enforcement is reached "
            f"only through `{sys.executable} -m ghsci.auth.activate`, which "
            "validates ownership, uploads migration, admin MFA and backups before "
            "writing the sentinel. Run the cutover sequence (docs/DEPLOY.md), "
            "or set GHSCI_AUTH__MODE=disabled|bootstrap."
        )


def check_store_marker(settings: AuthSettings, repo: IdentityRepository) -> None:
    """Enforced-mode second check: the ``auth_meta`` mirror must agree.

    Sentinel present + database marker absent is the shape of a restored
    pre-activation backup — fail closed with the repair instruction rather
    than serve a store whose sessions/generation predate the cutover (§4.0).
    """

    if settings.mode != "enforced":
        return
    if repo.get_meta(META_ACTIVATION) is None:
        raise ActivationStateError(
            "the activation sentinel exists but auth.sqlite carries no "
            "activation marker — this is what restoring a pre-activation "
            "backup looks like. Restore identity data only through "
            f"`{sys.executable} -m ghsci.auth.restore` (which re-mirrors the "
            "marker and bumps the session generation), or re-run the documented repair "
            "procedure. Refusing to serve."
        )
