"""Built-in example fixtures — declarative seed reconciliation on startup.

A built-in example (currently just Las Palmas) is a **fixture**: it must always
exist in a running install, and the user cannot remove or persistently modify it.
Its definition lives in one place — the frozen ``las_palmas_example_config()``
factory (``ghsci.settings.examples``). When that definition changes *in code*, the
running app must notice and self-heal: wipe the stale materialized data and
re-seed the current config.

``reconcile_builtin_examples`` is that reconcile, run from ``create_app`` right
after the orphaned-run reconcile (same "converge state to the desired shape on
startup" pattern). It is idempotent and cheap on the steady state.

The registry ``BUILTIN_EXAMPLES`` is the extension point: append a factory and it
is seeded, drift-reconciled, and delete-protected with no other change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import uuid4

from ghsci.catalog.resolution import hash_project_config
from ghsci.settings.examples import las_palmas_example_config
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.project_config import ProjectInUseError

_log = logging.getLogger(__name__)

#: The built-in example fixtures, as zero-arg factories returning a frozen
#: ``ProjectConfig``. Extension point: append a factory and it is seeded,
#: drift-reconciled, and delete-protected automatically.
BUILTIN_EXAMPLES: list[Callable[[], ProjectConfig]] = [las_palmas_example_config]

#: Codenames of the built-in fixtures — the delete-protection set (a fixture
#: can't be removed via ``DELETE /projects/{id}``). Computed once at import;
#: each factory is a cheap in-memory build.
BUILTIN_EXAMPLE_CODENAMES: frozenset[str] = frozenset(
    factory().codename for factory in BUILTIN_EXAMPLES
)


def reconcile_builtin_examples(backend: GlobalBackend) -> None:
    """Reconcile every built-in example fixture against its frozen definition.

    Safe to run on every startup: a current fixture costs one no-op
    ``save_draft`` + one read; a drifted or absent one is healed. Each fixture is
    isolated in its own try/except so a single broken factory never crashes boot.
    """
    for factory in BUILTIN_EXAMPLES:
        try:
            _reconcile_one(backend, factory())
        except Exception:  # noqa: BLE001 - a fixture must never crash startup
            _log.exception("failed to reconcile a built-in example fixture")


def _reconcile_one(backend: GlobalBackend, desired: ProjectConfig) -> None:
    desired_hash = hash_project_config(desired)[1]
    # Same serialization the ``GET /config/example`` endpoint serves, so a
    # re-hydrated draft round-trips identically.
    dump = desired.model_dump(mode="json", by_alias=True)

    # ``codename`` is UNIQUE, so this matches the one canonical fixture row (or
    # none). Any stale ``…_2`` duplicate a prior client minted has a different
    # codename and is left alone — server-side seeding now owns this identity, so
    # no new duplicates form.
    existing = next(
        (
            p
            for p in backend.project_config.list_projects()
            if p.codename == desired.codename
        ),
        None,
    )

    if existing is None:
        backend.project_config.save_draft(
            ProjectId(uuid4()),
            name=desired.name,
            codename=desired.codename,
            config=dump,
        )
        _log.info("seeded built-in example %r", desired.codename)
        return

    project_id = existing.id

    # Enforce draft == frozen config (clobbers any user edit → a fixture is not
    # persistently modifiable). The ``save_draft`` UPDATE path keeps the existing
    # codename when we pass the same one, so identity is stable.
    backend.project_config.save_draft(
        project_id,
        name=desired.name,
        codename=desired.codename,
        config=dump,
    )

    # Wipe materialized data ONLY when it was built from a different config. The
    # last successful apply's snapshot hash is the provenance of that data.
    last = backend.run.latest_succeeded(project_id, kind="apply")
    if last is None:
        return
    snapshot = backend.project_config.get_snapshot(last.config_snapshot_id)
    if snapshot.config_hash == desired_hash:
        return
    try:
        backend.reset_project(project_id)
        _log.info(
            "re-seeded built-in example %r: config changed, wiped stale data",
            desired.codename,
        )
    except ProjectInUseError:
        # A run is advancing this project right now; wiping it out would corrupt
        # state. Leave it — the next startup heals it.
        _log.warning(
            "built-in example %r drifted but a run is in flight; "
            "skipping data reset (heals next startup)",
            desired.codename,
        )
