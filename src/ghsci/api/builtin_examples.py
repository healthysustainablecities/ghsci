"""Built-in example fixtures — declarative seed reconciliation on startup.

A built-in example (currently just Las Palmas) is a **fixture**: an UNOWNED row
(``is_builtin_fixture``) that must always exist in a running install and that
nobody can remove or persistently modify. Its definition lives in one place — the
frozen ``las_palmas_template()`` factory (``ghsci.settings.examples``). When that
definition changes *in code*, the running app must notice and self-heal: wipe the
stale materialized data and re-seed the current config. Users' owned copies are
never reconciled.

``reconcile_builtin_examples`` is that reconcile, run from the ``build_app``
lifespan once the control plane is open (same "converge state to the desired
shape on startup" pattern as the orphaned-run reconcile). It needs the plane:
without it the drift check cannot read what config the materialized data was
built under, so a changed definition would re-save the draft and leave stale data
in place. It is idempotent and cheap on the steady state.

The registry ``BUILTIN_EXAMPLES`` is the extension point: append a factory and it
is seeded, drift-reconciled, and delete-protected with no other change.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

from ghsci._hashing import canonical_digest
from ghsci.api.maintenance_service import reset_project_data
from ghsci.bundled_data import (
    LAS_PALMAS_GTFS_ZIP,
    LAS_PALMAS_POP_TIF,
    LAS_PALMAS_REGION_GEOJSON,
)
from ghsci.settings.examples import las_palmas_template
from ghsci.settings.project_config import ProjectConfig
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.project_config import ProjectInUseError, ProjectRecord

_log = logging.getLogger(__name__)

#: The built-in example fixtures, as zero-arg factories returning a frozen
#: ``ProjectConfig``. Extension point: append a factory and it is seeded,
#: drift-reconciled, and delete-protected automatically.
BUILTIN_EXAMPLES: list[Callable[[], ProjectConfig]] = [las_palmas_template]

#: Codenames of the built-in fixtures — the delete-protection set (a fixture
#: can't be removed via ``DELETE /projects/{id}``). Computed once at import;
#: each factory is a cheap in-memory build.
BUILTIN_EXAMPLE_CODENAMES: frozenset[str] = frozenset(
    factory().codename for factory in BUILTIN_EXAMPLES
)


def is_builtin_fixture(project: ProjectRecord) -> bool:
    """Whether ``project`` is a server-seeded fixture row: UNOWNED, with a
    built-in codename. The one identity the reconcile and the delete guard
    share. An owned row with the same codename — an account's clone, a template
    instance, or the fixture handed to a user by ``--adopt-unowned`` — is that
    user's project."""
    return project.owner_id is None and project.codename in BUILTIN_EXAMPLE_CODENAMES


_BUNDLED_ASSET_NAMES = frozenset(
    {LAS_PALMAS_REGION_GEOJSON, LAS_PALMAS_POP_TIF, LAS_PALMAS_GTFS_ZIP}
)
_BUNDLED_PATH_MARKER = "/ghsci/loaders/data/"


def _stable_example_config_hash(config: ProjectConfig) -> str:
    """Hash a fixture config independently of its immutable release directory.

    BACK-COMPAT SHIM for pre-locator deployments: the fixture now stores stable
    ``package://ghsci.loaders.data/<name>`` locators (see ``ghsci.bundled_data``),
    which hash identically on every release with no rewriting. But a snapshot
    written by an older deployment still carries the release-local ABSOLUTE
    path; ``_normalize`` maps that old form onto the same locator so the first
    boot after the upgrade compares equal and does NOT wipe the user's computed
    example data. Deletable once no pre-locator snapshot can still exist.
    """

    def _normalize(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: _normalize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [_normalize(item) for item in value]
        if not isinstance(value, str):
            return value
        portable = value.replace("\\", "/")
        marker_index = portable.rfind(_BUNDLED_PATH_MARKER)
        if marker_index < 0:
            return value
        name = portable[marker_index + len(_BUNDLED_PATH_MARKER) :]
        if name not in _BUNDLED_ASSET_NAMES:
            return value
        return f"package://ghsci.loaders.data/{name}"

    return canonical_digest(_normalize(config.model_dump(mode="json", by_alias=True)))


def reconcile_builtin_examples(
    backend: GlobalBackend, plane: Any | None = None, *, strict: bool = False
) -> None:
    """Reconcile every built-in example fixture against its frozen definition.

    ``strict=False`` (startup): safe to run on every boot — a current fixture costs one
    no-op ``save_draft`` + one read; a drifted/absent one is healed; each fixture is
    isolated so a single broken factory never crashes boot.

    ``strict=True`` (factory reset): attempt every fixture, then RAISE an aggregate if
    any failed OR any expected fixture is still absent — so a reset that asked to
    re-seed never reports success while the example is missing. ``ProjectInUseError``
    (swallowed at startup) also propagates here.
    """
    failures: list[Exception] = []
    for factory in BUILTIN_EXAMPLES:
        try:
            _reconcile_one(backend, plane, factory(), strict=strict)
        except Exception as exc:  # noqa: BLE001 - a fixture must never crash startup
            if strict:
                failures.append(exc)
            else:
                _log.exception("failed to reconcile a built-in example fixture")
    if not strict:
        return
    if failures:
        raise BuiltinExampleReseedError(
            f"strict built-in example reseed failed: {failures!r}"
        )
    present = {
        p.codename
        for p in backend.project_config.list_projects()
        if is_builtin_fixture(p)
    }
    missing = BUILTIN_EXAMPLE_CODENAMES - present
    if missing:
        raise BuiltinExampleReseedError(
            f"strict reseed left built-in example(s) missing: {sorted(missing)}"
        )


def ensure_builtin_example(backend: GlobalBackend, owner_id: str) -> None:
    """Give one user their own copy of each built-in example (21_MULTI_USER.md §6.4).

    Ownership is fail-closed, so the server-seeded fixture — owned by nobody —
    is invisible to every account: a user who signed in saw an empty project
    list and no example at all. Each account therefore gets its own clone when
    it comes into existence.

    A clone, not a shared read-only exception: the example ships *configured,
    not computed*, so this is a draft-JSON copy with no materialized data
    behind it, and the copy is the user's — editable, runnable, deletable.
    The clone keeps the example's own codename: ``free_codename`` uniquifies
    per OWNER, and the seeded row is unowned, so nothing collides. That is
    also why delete-protection keys on ``owner_id IS NULL`` rather than on the
    codename — otherwise this copy would inherit the guard and the user could
    not delete their own project.

    Idempotent per owner, and never fatal: a caller is mid-acceptance, and an
    account that exists without its example is a far better outcome than a
    redeemed invite that reports failure.
    """
    for factory in BUILTIN_EXAMPLES:
        try:
            _clone_for_owner(backend, factory(), owner_id)
        except Exception:  # noqa: BLE001 - an example must never fail a sign-up
            _log.exception("failed to clone a built-in example for a new account")


def _clone_for_owner(
    backend: GlobalBackend, desired: ProjectConfig, owner_id: str
) -> None:
    # Recognise an existing copy by codename, which is what `free_codename`
    # varies (`base`, `base_2`, …). Cheap, and it makes a retry after a partial
    # failure hand the user one Las Palmas rather than a second.
    base = desired.codename
    owned = backend.project_config.list_projects_for_owner(owner_id)
    if any(p.codename == base or p.codename.startswith(f"{base}_") for p in owned):
        return
    backend.project_config.save_draft(
        ProjectId(uuid4()),
        name=desired.name,
        codename=base,
        config=desired.model_dump(mode="json", by_alias=True),
        create_if_absent=True,
        owner_id=owner_id,
    )
    _log.info("cloned built-in example %r for a new account", base)


class BuiltinExampleReseedError(RuntimeError):
    """A strict (factory-reset) built-in-example reseed did not converge — at least
    one fixture failed or is still absent. The caller reports the reset as failed and
    safely retryable."""


def _reconcile_one(
    backend: GlobalBackend,
    plane: Any | None,
    desired: ProjectConfig,
    *,
    strict: bool = False,
) -> None:
    desired_hash = _stable_example_config_hash(desired)
    # Same serialization the ``GET /config/example`` endpoint serves, so a
    # re-hydrated draft round-trips identically.
    dump = desired.model_dump(mode="json", by_alias=True)

    # ``codename`` is unique per OWNER, so at most one unowned row matches — the
    # fixture. Owned rows with this codename are users' projects and are never
    # touched; with none unowned, the fixture is re-seeded beside them.
    existing = next(
        (
            p
            for p in backend.project_config.list_projects()
            if is_builtin_fixture(p) and p.codename == desired.codename
        ),
        None,
    )

    if existing is None:
        backend.project_config.save_draft(
            ProjectId(uuid4()),
            name=desired.name,
            codename=desired.codename,
            config=dump,
            create_if_absent=True,  # seeding the example IS the create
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

    # Wipe materialized data ONLY when it was built from a different config.
    # Provenance comes from the workflow publication chain: the current
    # data-preparation output's pinned snapshot hash.
    built_hash = _built_config_hash(backend, plane, project_id)
    if built_hash is None:
        return
    if built_hash == desired_hash:
        return
    try:
        reset_project_data(backend, plane, project_id)
        _log.info(
            "re-seeded built-in example %r: config changed, wiped stale data",
            desired.codename,
        )
    except ProjectInUseError:
        # A run is advancing this project right now; wiping it out would corrupt
        # state. At startup we skip (the next startup heals it); under a strict
        # factory-reset reseed this must surface so the reset is reported failed.
        if strict:
            raise
        _log.warning(
            "built-in example %r drifted but a run is in flight; "
            "skipping data reset (heals next startup)",
            desired.codename,
        )


def _built_config_hash(
    backend: GlobalBackend, plane: Any | None, project_id: Any
) -> str | None:
    """The config hash the project's current build was produced under."""
    if plane is None:
        return None
    state = plane.phase_output.get_current(str(project_id), "", "data_preparation")
    # An invalidated pointer (a reset, a partial apply) still names its old
    # output, but nothing is served from it: there is no build to have drifted,
    # and comparing its hash would wipe the fixture again on every boot.
    if state is None or state.stale_since is not None:
        return None
    output = plane.phase_output.get_output(state.current_output_id)
    phase = (
        plane.workflow.get_phase(output.phase_run_id) if output is not None else None
    )
    workflow = (
        plane.workflow.get_workflow(phase.workflow_run_id)
        if phase is not None
        else None
    )
    if workflow is None or workflow.config_snapshot_id is None:
        return None
    try:
        snapshot = backend.project_config.get_snapshot(
            ConfigSnapshotId(UUID(workflow.config_snapshot_id))
        )
    except Exception:
        return None
    try:
        built_config = ProjectConfig.model_validate_json(snapshot.config_json)
    except Exception:
        # A malformed historical snapshot is genuine drift; retain the stored
        # hash so it cannot accidentally compare equal to the desired fixture.
        return str(snapshot.config_hash)
    return _stable_example_config_hash(built_config)
