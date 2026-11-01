"""The server edition overlay (ADR 0007 P0 seam 7; ADR 0008).

Loaded by ``ghsci.api.create_app_from_deployment`` when ``GHSCI_EDITION=server``,
by convention: edition ``x`` lives in package ``ghsci_x`` and exposes
``register_edition()``. The core package therefore names nothing here — the only
coupling is a string.

Registered here:

- ``storage.backend = "postgres"`` — the Postgres/PostGIS adapter, via
  ``ghsci.storage.manager.register_backend``.

Still to come:

- (reserved) a run launcher via
  ``ghsci.launch.run_launcher.register_run_launcher`` — not yet registered;
  ``queue.backend`` currently selects only ``local``.

Selecting the server edition selects Postgres: ``storage.backend`` defaults to
``postgres`` when ``edition == "server"`` (a decided reversal of the earlier
"registering is not selecting" default — the default lives in the core's
edition field, so the OVERLAY still changes nothing by itself, which is what
ADR 0007 invariant 1 actually constrains). An explicit
``GHSCI_STORAGE__BACKEND=duckdb`` remains a supported opt-out; the community
edition keeps DuckDB and needs no external services, which is why it is the
default edition.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ghsci.settings.deployment import DeploymentConfig
    from ghsci.storage.interfaces.backend import GlobalBackend

__all__ = ["open_postgres_backend", "register_edition"]


def register_edition() -> None:
    """Register this edition's adapters. Called once, before the app is built.

    Registration must precede selection: ``create_app_from_deployment`` resolves
    ``storage.backend`` and ``queue.backend`` after calling this, and an adapter
    that has not registered by then does not exist yet.

    Safe to call more than once in a process, which is not hypothetical:
    ``create_app_from_deployment`` runs this every time it builds an app, and a
    test suite (or a host serving several configurations) builds many.
    Re-registering THIS edition's own adapter under its own name is not the
    mistake ``register_backend`` guards against — that guard is for two *different*
    adapters answering to one name, and it still fires for anyone else, because
    this skips only when the name is already taken by the registration below.
    """
    from ghsci.storage.manager import register_backend, registered_backends

    if "postgres" in registered_backends():
        return
    register_backend("postgres", open_postgres_backend)


def open_postgres_backend(deployment: DeploymentConfig) -> GlobalBackend:
    """Build the Postgres global handle from deployment config.

    The annotated return type is the point, not decoration: assigning
    ``PostgresBackend`` to a ``GlobalBackend``-typed slot is where ``mypy``
    checks it structurally satisfies the port. That check is how the adapter is
    known to be complete, which is why this signature must not weaken to
    ``Any``.

    Imported inside the function so that importing this package does not import
    psycopg — an edition installed but not selected should not pay for the
    driver.
    """
    from ghsci_server.storage_postgres import PostgresBackend

    storage = deployment.storage
    if storage.dsn is None or not storage.dsn.get_secret_value():
        raise ValueError(
            "storage.backend='postgres' requires storage.dsn "
            "(set GHSCI_STORAGE__DSN); it is empty"
        )
    return PostgresBackend(
        dsn=storage.dsn.get_secret_value(),
        schema=storage.schema_name,
        migrate_on_start=storage.migrate_on_start,
        runtime_role=(
            "ghsci_app"
            if storage.app_dsn is not None
            else {
                "owner": None,
                "application": "ghsci_app",
                "maintenance": "ghsci_maintenance",
            }[storage.runtime_role]
        ),
        # Background/admin work has a deliberately small separate pool. It
        # must not silently double the request pool's connection budget.
        min_size=min(storage.pool.min_size, 1)
        if storage.runtime_role == "maintenance"
        else storage.pool.min_size,
        max_size=min(storage.pool.max_size, 2)
        if storage.runtime_role == "maintenance"
        else storage.pool.max_size,
        # Edition plus process ROLE: an API process and an apply worker share
        # a pool configuration but are worth telling apart in
        # `pg_stat_activity`, which is the whole reason the field is set at
        # all. The worker entrypoint sets GHSCI_PROCESS_ROLE before opening
        # its backend; anything else is the API.
        application_name=(
            f"ghsci-{deployment.edition}-{os.environ.get('GHSCI_PROCESS_ROLE', 'api')}"
        ),
        idle_in_transaction_timeout_s=storage.pool.idle_in_transaction_timeout_s,
        # Batch work gets its own ceiling: a worker's runaway statement must
        # fail promptly, while the API pool keeps the operator's setting.
        statement_timeout_s=(
            deployment.executor.statement_timeout_s
            if os.environ.get("GHSCI_PROCESS_ROLE") == "worker"
            else storage.pool.statement_timeout_s
        ),
        tile_statement_timeout_s=storage.pool.tile_statement_timeout_s,
        timeout_s=storage.pool.timeout_s,
        app_dsn=(storage.app_dsn.get_secret_value() if storage.app_dsn else None),
        deployment=deployment,
    )
