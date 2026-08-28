"""The server edition overlay (ADR 0007 P0 seam 7; ADR 0008).

Loaded by ``ghsci.api.build_app`` when ``GHSCI_EDITION=server``, by convention:
edition ``x`` lives in package ``ghsci_x`` and exposes ``register_edition()``. The
core package therefore names nothing here — the only coupling is a string.

Registered here:

- ``storage.backend = "postgres"`` — the Postgres/PostGIS adapter, via
  ``ghsci.storage.manager.register_backend``.

Still to come:

- a run launcher, via ``ghsci.api.run_launcher.register_run_launcher``
  (selected by ``queue.backend``).

Registering a name does not select it. A deployment that loads this overlay but
leaves ``storage.backend`` at its default still runs on DuckDB, byte for byte —
which is ADR 0007 invariant 1: the overlay must never change behaviour it has
not been asked for, or the two editions drift by omission rather than by
decision.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ghsci.settings.deployment import DeploymentConfig
    from ghsci.storage.interfaces.backend import GlobalBackend

__all__ = ["open_postgres_backend", "register_edition"]


def register_edition() -> None:
    """Register this edition's adapters. Called once, before the app is built.

    Registration must precede selection: ``build_app`` resolves
    ``storage.backend`` and ``queue.backend`` after calling this, and an adapter
    that has not registered by then does not exist yet.

    Safe to call more than once in a process, which is not hypothetical:
    ``build_app`` runs this every time it builds an app, and a test suite (or a
    host serving several configurations) builds many. Re-registering THIS
    edition's own adapter under its own name is not the mistake
    ``register_backend`` guards against — that guard is for two *different*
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
    if not storage.dsn:
        raise ValueError(
            "storage.backend='postgres' requires storage.dsn "
            "(set GHSCI_STORAGE__DSN); it is empty"
        )
    return PostgresBackend(
        dsn=storage.dsn,
        schema=storage.schema_name,
        min_size=storage.pool.min_size,
        max_size=storage.pool.max_size,
        # The process ROLE, not the product name: an API worker and an
        # orchestration worker share a pool configuration but are worth telling
        # apart in `pg_stat_activity`, which is the whole reason the field is
        # set at all.
        application_name=f"ghsci-{deployment.edition}",
        idle_in_transaction_timeout_s=storage.pool.idle_in_transaction_timeout_s,
        statement_timeout_s=storage.pool.statement_timeout_s,
        deployment=deployment,
    )
