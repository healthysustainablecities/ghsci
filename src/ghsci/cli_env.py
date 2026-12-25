"""``.env`` loading for the operator CLIs.

``DeploymentConfig`` reads **environment variables only** — it has no
``env_file`` in its ``SettingsConfigDict``, and that is deliberate: a settings
class that silently read a file from the working directory would let a
developer's ``.env`` leak into every test run and make results depend on which
directory pytest was launched from.

The server never needed one. ``make dev`` sources ``.env`` into the
environment (``Makefile``), and the systemd unit uses ``EnvironmentFile=``. The
CLIs had neither, so ``python -m ghsci.auth.activate`` on a production box read
defaults: ``mode=disabled``, the default sentinel path, and ``data/`` relative
to whatever directory the operator happened to be standing in. It would then
validate a deployment that does not exist and report success — which is the
worst possible failure for the one command that decides whether enforcement is
safe to switch on.

So the CLIs load it explicitly, here, once.

**Only ``GHSCI_``-prefixed keys are applied.** Sourcing the whole file (what
``make dev`` does) would also export unrelated entries — a real ``.env`` in
this repo carries ``PORT`` and ``ORIGIN`` left over from the Node adapter — and
``DeploymentConfig`` forbids extras, so handing it those turns a working
deployment into a startup error.

**The real environment always wins.** A value already exported is one the
operator set for this invocation on purpose; a file must not override it. Same
precedence as ``EnvironmentFile=``, so a CLI behaves the way the service does.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ghsci.editions import load_edition_overlay
from ghsci.settings import DeploymentConfig


#: Where to look when nothing is specified, in order. The install root first
#: (that is where the deployed ``.env`` lives, and an operator runs these from
#: wherever they happen to be), then the working directory for a dev checkout.
def default_env_paths() -> list[Path]:
    app_dir = Path(os.environ.get("GHSCI_APP_DIR", "/opt/ghsci"))
    return [app_dir / ".env", Path(".env")]


def load_env_file(explicit: Path | None = None) -> Path | None:
    """Apply a ``.env`` into ``os.environ``; return the file used, or ``None``.

    An ``explicit`` path that does not exist raises — an operator who names a
    file is entitled to be told it is not there, rather than silently getting
    defaults. A missing *default* file is fine: a deployment configured purely
    through the environment is legitimate.
    """

    # python-dotenv's public API, not pydantic-settings' read_env_file: the
    # latter is deprecated in 2.15 (removed next release) and its suggested
    # replacement is a private classmethod. dotenv_values is what it wrapped.
    from dotenv import dotenv_values

    candidates = [explicit] if explicit is not None else default_env_paths()
    for candidate in candidates:
        if not candidate.is_file():
            if explicit is not None:
                raise FileNotFoundError(f"no such env file: {candidate}")
            continue
        for key, value in dotenv_values(candidate).items():
            name = key.upper()
            # Prefix filter, and environment-wins precedence. Both are
            # documented in the module docstring; neither is incidental.
            if name.startswith("GHSCI_") and name not in os.environ:
                os.environ[name] = "" if value is None else value
        return candidate
    return None


@dataclass(frozen=True)
class CliContext:
    """What a CLI needs after configuration is resolved."""

    deployment: DeploymentConfig
    env_file: Path | None
    app_dir: Path

    def describe(self) -> str:
        return (
            f"configuration: {self.env_file}"
            if self.env_file
            else ("configuration: environment only")
        )


def load_cli_context(explicit: Path | None = None) -> CliContext:
    """Resolve configuration from ``.env``, then put the environment back.

    The restore is not tidiness. ``load_env_file`` mutates ``os.environ``,
    which is exactly right for a process that exists to run one command and
    exit — but these ``main()`` functions are also called **in-process** by the
    end-to-end tests, and a leaked ``GHSCI_AUTH__MODE=enforced`` from the
    repository's own ``.env`` then reconfigures every test that runs after it.
    That is a whole test session failing for reasons invisible in its own
    source. Applying the file only long enough to build the settings object
    keeps the blast radius to this call.
    """

    saved = dict(os.environ)
    try:
        env_file = load_env_file(explicit)
        deployment = DeploymentConfig()
        # As the API and the apply worker do: a server edition's Postgres
        # adapter exists only once its overlay has registered it.
        load_edition_overlay(deployment.edition)
        return CliContext(
            deployment=deployment,
            env_file=env_file,
            app_dir=Path(os.environ.get("GHSCI_APP_DIR", "/opt/ghsci")),
        )
    finally:
        os.environ.clear()
        os.environ.update(saved)


def add_env_file_argument(parser: object) -> None:
    """The shared ``--env-file`` flag, so every CLI spells it identically."""

    parser.add_argument(  # type: ignore[attr-defined]
        "--env-file",
        type=Path,
        default=None,
        help=(
            "deployment .env to load before reading configuration "
            "(default: $GHSCI_APP_DIR/.env, then ./.env)"
        ),
    )


__all__ = [
    "CliContext",
    "add_env_file_argument",
    "default_env_paths",
    "load_cli_context",
    "load_env_file",
]
