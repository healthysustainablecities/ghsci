"""The server edition overlay loads for real (ADR 0007 P0 seam 7; ADR 0008).

`test_edition_overlay_hook.py` exercises the hook against `sys.modules` stubs.
This one uses the real package under its conventional name.

It does NOT, on its own, prove the overlay ships. The editable install is a plain
`.pth` pointing at `src/`, and `pytest.ini` sets `pythonpath = src`, so ANY
directory under `src/` imports whether or not a wheel would contain it — an
earlier version of this docstring claimed otherwise and was wrong.
`test_the_overlay_is_actually_packaged` below is the check that holds.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.editions import load_edition_overlay
from ghsci.settings.deployment import DeploymentConfig

pytestmark = pytest.mark.unit


def test_the_server_edition_loads_from_the_installed_package() -> None:
    """`GHSCI_EDITION=server` must find `ghsci_server.register_edition`."""
    load_edition_overlay("server")  # raises if missing, or if the entry is absent


def test_the_overlay_registers_postgres_and_nothing_else_yet() -> None:
    """What the overlay adds, stated exactly.

    The run launcher is still the community one — an overlay must never change
    behaviour it has not explicitly registered, or the editions drift by
    accident rather than by decision (ADR 0007, invariant 1). Asserting the
    full tuple rather than membership is what keeps that honest: a launcher
    registered by accident fails here instead of shipping.
    """
    from ghsci.launch.run_launcher import registered_run_launchers
    from ghsci.storage.manager import registered_backends

    load_edition_overlay("server")

    assert registered_backends() == ("duckdb", "postgres")
    assert registered_run_launchers() == ("local",)


def test_the_server_edition_defaults_to_postgres_and_opting_out_works() -> None:
    """The server edition's storage default IS Postgres — a decided reversal
    of the earlier "registering is not selecting" default, made in the core's
    edition field rather than the overlay (the overlay still changes nothing
    by itself; ADR 0007's invariant is about the overlay). What must survive
    the reversal is the opt-out: an explicit `storage.backend` always wins,
    by kwarg or by env, so a server-edition install can still say DuckDB."""
    load_edition_overlay("server")

    assert (
        DeploymentConfig.model_validate({"edition": "server"}).storage.backend
        == "postgres"
    )
    assert (
        DeploymentConfig.model_validate(
            {"edition": "server", "storage": {"backend": "duckdb"}}
        ).storage.backend
        == "duckdb"
    )
    # The community edition is untouched: its default stays the engine that
    # needs no external services, which is why it is the default edition.
    assert DeploymentConfig().storage.backend == "duckdb"


def test_selecting_postgres_without_a_dsn_fails_with_a_usable_message() -> None:
    """`storage.dsn` is the one thing the factory cannot default. Failing here
    names the setting; failing inside psycopg would name a connection string
    nobody wrote."""
    import ghsci_server

    # `backend` is omitted on purpose: the server edition now selects
    # postgres by default, and the missing-DSN failure is exactly what a
    # deployment that sets only GHSCI_EDITION=server would hit.
    deployment = DeploymentConfig.model_validate(
        {"edition": "server", "storage": {"dsn": None}}
    )

    with pytest.raises(ValueError, match="requires storage.dsn"):
        ghsci_server.open_postgres_backend(deployment)


def test_the_edition_is_selectable_by_configuration() -> None:
    deployment = DeploymentConfig.model_validate({"edition": "server"})
    assert deployment.edition == "server"


def test_the_overlay_is_actually_packaged() -> None:
    """The overlay must be in a built wheel, not merely importable from a source
    checkout.

    `pyproject.toml` discovers packages with `include = ["ghsci*"]`, which happens
    to match `ghsci_server` — happens to, because nothing said so on purpose. If a
    future narrowing of that glob dropped the overlay, every test here would still
    pass (they import through the source path) and `GHSCI_EDITION=server` would
    fail only on a deployed install.
    """
    from setuptools import find_packages

    top_level = {
        p.split(".")[0] for p in find_packages(where="src", include=["ghsci*"])
    }

    assert "ghsci_server" in top_level


def test_the_server_edition_boots_through_the_public_entry_point(tmp_path: Any) -> None:
    """End to end, not just the hook: `create_app_from_deployment` with
    `edition=server` and the explicit DuckDB opt-out must produce a working
    app on the community adapters. The opt-out is in the deployment because
    the server edition now defaults to Postgres — without it this test would
    need a live database; the Postgres-default boot is covered by the
    DSN-gated `test_the_api_boots_on_postgres_and_serves`."""
    from ghsci.api import create_app_from_deployment

    app = create_app_from_deployment(
        DeploymentConfig.model_validate(
            {
                "edition": "server",
                "storage": {
                    "backend": "duckdb",
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "g.duckdb"),
                    "project_db_dir": str(tmp_path / "p"),
                    "uploads_dir": str(tmp_path / "u"),
                },
            }
        )
    )

    assert type(app.state.run_launcher).__name__ == "LocalRunLauncher"
    assert type(app.state.backend).__name__ == "DuckdbBackend"
