"""Resolve a project's snapshot into orchestrator arguments.

Per ``12_ORCHESTRATION.md`` "DAG construction (at apply time)": the
apply path picks a set of indicators from the snapshot's intent,
walks back to the loaders that produce their inputs, and prepares
``sources`` + ``params_by_role`` for each loader.

Slice-2 scope (matching the M5 acceptance ledger — population
vertical slice only):

- The indicator selection is **filtered by feasibility against the
  loader chain in this apply** (per the architecture's planner
  contract: read-only metadata work, no canonical I/O). An
  indicator is schedulable iff every declared input
  (``FeatureInput`` / ``ObservationInput`` / ``IndicatorResultInput``)
  can be satisfied by:

    1. A loader in this apply (via its ``LoaderSpec.produces_*``
       declarations), OR
    2. Existing project state (features / observations / current
       succeeded indicator result_sets from prior applies), OR
    3. Another indicator that is itself schedulable (transitive,
       with cycle detection).

  Composite indicators (Family 3 / Family 4 / Family 5) are
  satisfiable only when their full upstream chain bottoms out in
  loader-produced or already-present data. This closes the M10.4
  regression where 25 newly-registered indicators were auto-
  scheduled by every apply, failing because their leaf inputs
  (sample_point distances, AccessibilityLoader densities) weren't
  produced by the population apply's loader chain. Per-indicator
  override via ``ApplyRequest.indicator_selection`` lands when the
  API surface needs to subset further.
- The loader chain is the topological closure of the indicator's
  inputs — for ``population_per_sqkm`` this is ``[RegionLoader,
  RasterGridLoader]``, resolved by ``build_apply_dag``. (Pre-M10.6.4
  it was ``[RegionLoader, GridLoader, GhsPopLoader]`` — the synthetic-
  grid + zonal-stats pattern. Replaced by the raster-native pattern
  where each raster pixel IS a grid_cell, no separate tessellation
  needed.)
- Feature types (``region``, ``grid_cell``) are upserted on demand
  by the resolver. Real catalog-driven types land when the
  feature-type registry expands.
- Data sources are auto-registered via
  ``SourceCatalogRepository.register_or_get_source`` keyed on the
  loader's ``integration_role``; ``SourceSelection.params`` from
  the project config carries loader-specific knobs (``source_path``,
  ``cell_size_deg``).
- ``params_by_role`` is built from ``ProjectConfig.region`` (bbox)
  + ``SourceSelection.params``.

Anything outside this v1 envelope (file/place region, custom OSM
source, GTFS feeds, scenario-overlay materialization knobs) raises
``UnresolvableConfigError`` so the API surface returns a 400 with
a clear "not yet supported" detail rather than silently erroring
mid-apply.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.region import RegionFromBounds
from ghsci.storage.errors import StorageError
from ghsci.storage.ids import DataSourceId


class UnresolvableConfigError(StorageError):
    """Raised when the project config can't be turned into an apply
    plan (e.g. file/place region, missing required params). v1's API
    surface maps this to RFC 9457 400 ``unresolvable_config``."""

    code = "unresolvable_config"


class ResolvedApplyArgs(BaseModel):
    """Output of ``resolve_apply_args``."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    loader_classes: list[type]
    indicator_slugs: list[str]
    sources: dict[str, DataSourceId]
    params_by_role: dict[str, dict[str, Any]]


def _resolve_schedulable_indicator_slugs(
    *,
    loader_classes: list[type],
    project_backend: Any,
    params_by_role: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Filter the registered indicator catalog to those whose
    declared inputs are satisfiable in this apply.

    Per ``10_INDICATOR_EXECUTION.md`` "Planner contract": this is
    pure read-only metadata work — the function inspects each
    indicator's ``inputs`` and decides whether they can be
    satisfied by (a) a loader in this apply that declares the
    matching ``produces_*``, (b) data already present in the
    project from prior applies, or (c) another schedulable
    indicator (transitive, cycle-safe).

    Returns slugs in topological order so the orchestrator can
    schedule composites strictly after their dependencies.

    Indicators whose inputs cannot be satisfied are omitted (not
    failed): per the architecture's planner contract, scheduling
    an unrunnable indicator is a planner error to be avoided, not
    a worker error to be reported. The caller can still request
    those indicators explicitly (future
    ``ApplyRequest.indicator_selection``); when explicitly
    requested, the planner instead emits a ``block`` decision so
    the API can return a clear 4xx.
    """
    from ghsci.indicators.idl import (
        AssetInput,
        FeatureInput,
        IndicatorResultInput,
        ObservationInput,
        ParameterInput,
    )

    # ---- 1. Gather producer/availability sets ---------------------

    produced_feature_types: set[str] = set()
    produced_observation_keys: set[str] = set()
    for cls in loader_classes:
        spec = getattr(cls, "__loader_spec__", None)
        if spec is None:
            continue
        produced_feature_types.update(spec.produces_feature_types)
        produced_observation_keys.update(spec.produces_observation_keys)
        # Per-instance ``attribute_key`` augments the static spec
        # for general-purpose loaders (e.g. RasterGridLoader, which
        # is configurable for any raster product). The static spec
        # can't enumerate every possible attribute key; the planner
        # must additionally consider what the resolved params will
        # cause the loader to emit. Without this, a pop-configured
        # RasterGridLoader instance writes ``population_total``
        # observations but the planner thinks no loader produces
        # them and silently schedules zero indicators (Codex M10.6.4
        # round-2 finding #1).
        if params_by_role is not None:
            instance_params = params_by_role.get(spec.integration_role, {})
            instance_attr_key = instance_params.get("attribute_key")
            if isinstance(instance_attr_key, str):
                produced_observation_keys.add(instance_attr_key)

    # Project state from prior applies. Reads are best-effort —
    # missing list/list_attribute_keys methods are treated as
    # "nothing prior" rather than blocking the resolver.
    available_feature_types: set[str] = set()
    try:
        for ft in project_backend.feature_type.list():
            available_feature_types.add(ft.type_slug)
    except (AttributeError, NotImplementedError):
        pass

    # Per-ObservationInput / per-IndicatorResultInput lookups
    # against prior project state are issued lazily inside the
    # feasibility loop below — one short query per declared input
    # via the protocol's existing read methods
    # (``list_current_observations`` / ``find_current_succeeded_result_set``).
    # Bulk pre-enumeration would require a new repository
    # capability and is unnecessary at the catalog sizes the v1
    # planner sees (≤ ~30 indicators × ≤ 4 inputs each).

    # ---- 2. Topo-sort indicator specs by IndicatorResultInput edges -

    specs_by_slug = {s.slug: s for s in indicator_registry.all_specs()}

    def _deps(slug: str) -> list[str]:
        spec = specs_by_slug[slug]
        return [
            inp.dependency_indicator_slug
            for inp in spec.inputs.values()
            if isinstance(inp, IndicatorResultInput)
        ]

    ordered: list[str] = []
    visited: dict[str, str] = {}  # slug -> "visiting" | "done"
    for slug in specs_by_slug:
        # Iterative DFS to avoid recursion limits on large catalogs
        # AND to detect cycles cleanly (cycles raise; sync-time
        # validation should already have rejected them, but defend
        # in depth).
        stack = [(slug, iter(_deps(slug)))]
        while stack:
            cur, it = stack[-1]
            if visited.get(cur) == "done":
                stack.pop()
                continue
            visited.setdefault(cur, "visiting")
            try:
                nxt = next(it)
                if nxt not in specs_by_slug:
                    continue  # dependency not registered; will fail below
                if visited.get(nxt) == "visiting":
                    raise UnresolvableConfigError(
                        f"indicator dependency cycle detected: {nxt!r} "
                        f"is reachable from itself via {cur!r}"
                    )
                if visited.get(nxt) != "done":
                    stack.append((nxt, iter(_deps(nxt))))
            except StopIteration:
                visited[cur] = "done"
                ordered.append(cur)
                stack.pop()

    # ---- 3. Feasibility pass (in topo order) ----------------------

    schedulable: set[str] = set()

    def _feature_input_ok(inp: FeatureInput) -> bool:
        return (
            inp.feature_type_slug in produced_feature_types
            or inp.feature_type_slug in available_feature_types
        )

    def _observation_present_in_prior_state(
        attribute_key: str, feature_type_slug: str
    ) -> bool:
        """Probe whether at least one current observation exists
        in the project for this (attribute_key, feature_type_slug).

        Uses ``list_current_observations`` (the existing protocol
        method); short-circuits on the first row. Treats repository
        errors as "not present" — better to under-schedule than to
        crash the planner on a transient backend issue.
        """
        try:
            rows = project_backend.observation.list_current_observations(
                attribute_key=attribute_key,
                feature_type_slug=feature_type_slug,
                scenario_id=None,
            )
        except (AttributeError, NotImplementedError):
            return False
        return bool(rows)

    def _observation_input_ok(inp: ObservationInput) -> bool:
        if inp.feature_type_slug is None:
            return False
        if inp.attribute_key in produced_observation_keys:
            # Loader-side declaration matches; assume it lands on
            # the right feature type (loader spec doesn't carry
            # per-attribute feature_type pinning today).
            return True
        return _observation_present_in_prior_state(
            inp.attribute_key, inp.feature_type_slug
        )

    def _upstream_result_present_in_prior_state(slug: str) -> bool:
        """Probe whether the upstream indicator has a current
        succeeded result_set in the project — matches the worker's
        own resolution path for ``IndicatorResultInput`` (per
        ``10_INDICATOR_EXECUTION.md`` "Worker contract" item 2).
        """
        try:
            rs = project_backend.indicator_result.find_current_succeeded_result_set(
                indicator_slug=slug,
                scenario_id=None,
            )
        except (AttributeError, NotImplementedError):
            return False
        return rs is not None

    def _result_input_ok(inp: IndicatorResultInput) -> bool:
        # Either the upstream is scheduled to run in this apply
        # (clause c — transitive feasibility), OR a current
        # succeeded result_set already exists from a prior apply
        # (clause b — prior project state).
        if inp.dependency_indicator_slug in schedulable:
            return True
        return _upstream_result_present_in_prior_state(inp.dependency_indicator_slug)

    for slug in ordered:
        spec = specs_by_slug[slug]
        ok = True
        for inp in spec.inputs.values():
            if isinstance(inp, FeatureInput):
                ok = _feature_input_ok(inp)
            elif isinstance(inp, ObservationInput):
                ok = _observation_input_ok(inp)
            elif isinstance(inp, IndicatorResultInput):
                ok = _result_input_ok(inp)
            elif isinstance(inp, AssetInput | ParameterInput):
                # AssetInput / ParameterInput are not yet supported
                # by the v1 worker (see worker.py docstring); treat
                # as not-satisfiable so we don't schedule something
                # the worker can't run.
                ok = False
            if not ok:
                break
        if ok:
            schedulable.add(slug)

    # Return in topo order so composites schedule after deps.
    return [s for s in ordered if s in schedulable]


def _stage_source_file(
    source_path: Any,
    *,
    uploads_dir: Any,
    staging_dir: Any,
    max_size_bytes: int | None,
) -> tuple[str, str]:
    """Validate ``source_path`` AND stage a copy into the API-
    controlled ``staging_dir``. Returns the staged copy's path so
    every downstream read (loader fingerprint + fetch_raw) operates
    on bytes that are already inside the API process's trust
    boundary. This closes the validate-vs-read TOCTOU window
    that pure path validation could not (Codex M6 reviews #11/12/13).

    Steps:
    1. ``os.open(O_RDONLY | O_NOFOLLOW)`` — refuses to open a
       symlink at the leaf. If the original path was replaced with
       a symlink between the request arriving and now, the open
       fails cleanly.
    2. ``fstat`` the open fd to enforce ``max_size_bytes`` against
       the actual inode (not a separately-statted path that
       could lie).
    3. ``relative_to(uploads_dir)`` against the resolved-via-
       ``/proc/self/fd``-style canonicalization (we use
       ``os.path.realpath`` on a fresh ``/dev/fd/<fd>``
       equivalent: ``os.readlink('/proc/self/fd/<fd>')`` on
       Linux; on macOS ``F_GETPATH`` via fcntl. Cross-platform
       fallback: resolve the original path AFTER opening but
       trust the open's NOFOLLOW + fstat checks).
    4. Stream-copy the open fd into a fresh file under
       ``staging_dir``. Return that path.

    Subsequent reads use the staged copy — an attacker mutating
    ``uploads_dir`` after this returns can't redirect them. The
    staged copy is left for the run's lifetime (cleanup is a
    follow-up alongside scratch_dir TTL).

    Returns ``(staged_path, content_sha256)``. The content hash is
    computed in-stream during the copy so the API handler can
    fold it into the apply identity (Codex M6 review #14: same
    path + different file bytes used to collide on the
    pre-staging config_hash)."""
    import hashlib
    import os
    import tempfile
    from pathlib import Path as _Path

    root = _Path(uploads_dir).resolve(strict=False)
    candidate = _Path(source_path)

    # Compute the relative path of ``candidate`` under ``root`` WITHOUT
    # resolving the candidate's leaf — otherwise a leaf symlink would
    # be silently followed and we'd walk the symlink TARGET's name
    # instead of the original. Try lexical first; if that fails (e.g.
    # macOS ``/var`` vs ``/private/var`` aliasing), fall back to a
    # parent-only resolve so we keep the leaf name as-typed.
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        try:
            parent_canonical = candidate.parent.resolve(strict=False)
            relative = (parent_canonical / candidate.name).relative_to(root)
        except ValueError as exc:
            raise UnresolvableConfigError(
                f"sources.population.params.source_path resolves outside "
                f"the configured uploads directory ({root!s})."
            ) from exc

    parts = relative.parts
    if not parts:
        raise UnresolvableConfigError(
            "sources.population.params.source_path resolves to the "
            "uploads directory itself; expected a file under it."
        )

    # Codex M6 review #26: ``Path.relative_to`` is purely lexical;
    # ``/uploads/../outside.csv`` resolves to relative parts
    # ``('..', 'outside.csv')`` and the openat walk below would then
    # open ``..`` with ``dir_fd=uploads_fd``, escaping the sandbox.
    # Refuse any traversal component outright. The candidate must
    # name a file *inside* uploads_dir directly; clients that need
    # legitimate `..` semantics should normalize before sending.
    for part in parts:
        if part in ("..", "."):
            raise UnresolvableConfigError(
                f"sources.population.params.source_path "
                f"{source_path!r} contains a {part!r} traversal "
                "component; the uploads sandbox refuses traversal."
            )

    # Pre-walk lstat: refuse if any component on the candidate's
    # path is a symlink. ``is_symlink`` uses lstat (does not
    # follow), so this catches inside-symlinks (link → another
    # in-sandbox file) that the openat NOFOLLOW walk below also
    # catches but with a less actionable error. Operators who
    # need linked-in uploads should resolve them at upload time.
    walk_path = root
    for part in parts:
        walk_path = walk_path / part
        try:
            if walk_path.is_symlink():
                raise UnresolvableConfigError(
                    f"sources.population.params.source_path "
                    f"{source_path!r} traverses a symlink at "
                    f"{walk_path!s}; the uploads sandbox refuses "
                    "symlinks anywhere on the path to close the "
                    "validate-vs-read TOCTOU window."
                )
        except OSError as exc:
            raise UnresolvableConfigError(
                f"could not stat {walk_path!s}: {exc}"
            ) from exc

    # Walk the path one component at a time using ``dir_fd``-relative
    # opens, each with ``O_NOFOLLOW``. This makes EVERY component
    # symlink-safe — even a parent-dir swap between validation and
    # open can't redirect the read, because we navigate through
    # already-opened directory file descriptors rather than
    # re-walking the path string. Codex M6 review #17 caught the
    # parent-swap TOCTOU that the prior leaf-only NOFOLLOW left
    # exposed.
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        cur_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise UnresolvableConfigError(
            f"could not open uploads_dir {root!s}: {exc}"
        ) from exc

    src_fd: int | None = None
    try:
        for idx, part in enumerate(parts):
            is_leaf = idx == len(parts) - 1
            flags = os.O_RDONLY | nofollow
            if not is_leaf:
                flags |= os.O_DIRECTORY
            try:
                next_fd = os.open(part, flags, dir_fd=cur_fd)
            except FileNotFoundError as exc:
                raise UnresolvableConfigError(
                    f"sources.population.params.source_path "
                    f"{source_path!r} does not exist"
                ) from exc
            except OSError as exc:
                if exc.errno in (40, 62):
                    raise UnresolvableConfigError(
                        f"sources.population.params.source_path "
                        f"{source_path!r} traverses a symlink at "
                        f"{part!r}; the uploads sandbox refuses "
                        "symlinks anywhere on the path to close the "
                        "validate-vs-read TOCTOU window."
                    ) from exc
                raise UnresolvableConfigError(
                    f"could not open path component {part!r} under {root!s}: {exc}"
                ) from exc
            os.close(cur_fd)
            cur_fd = next_fd
        # ``cur_fd`` now points at the leaf file via the
        # symlink-free chain.
        src_fd = cur_fd
        cur_fd = -1
    finally:
        if cur_fd >= 0:
            try:
                os.close(cur_fd)
            except OSError:
                pass

    if src_fd is None:
        # Defensive — control flow above always assigns or raises.
        raise UnresolvableConfigError(
            f"could not open {source_path!r}: walk completed without leaf fd"
        )

    import stat as _stat

    try:
        stat_result = os.fstat(src_fd)
        # Codex M6 review #23: refuse non-regular files BEFORE creating
        # the staged tempfile. A directory under uploads_dir would
        # otherwise pass fstat sizing, get a NamedTemporaryFile created
        # for it, and only fail on the read loop — surfacing as a
        # generic 500 AND leaving the empty staged file behind. Same
        # surface for FIFOs/sockets/devices: not legitimate sources.
        if not _stat.S_ISREG(stat_result.st_mode):
            raise UnresolvableConfigError(
                f"sources.population.params.source_path is not a regular "
                f"file (mode {oct(stat_result.st_mode)}); the uploads "
                f"sandbox accepts regular files only."
            )
        if max_size_bytes is not None and stat_result.st_size > max_size_bytes:
            raise UnresolvableConfigError(
                f"sources.population.params.source_path is "
                f"{stat_result.st_size:_} bytes; max permitted is "
                f"{max_size_bytes:_}."
            )

        staging_root = _Path(staging_dir)
        staging_root.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        # Track the staged path so we can unlink it on read errors —
        # Codex M6 review #23 caught a leak path where a copy/read
        # exception after NamedTemporaryFile(delete=False) left the
        # empty/partial staged file behind.
        staged_path: _Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=staging_root,
                prefix="staged_",
                suffix=candidate.suffix or "",
                delete=False,
            ) as out:
                staged_path = _Path(out.name)
                with os.fdopen(src_fd, "rb", closefd=False) as fp:
                    while True:
                        buf = fp.read(64 * 1024)
                        if not buf:
                            break
                        digest.update(buf)
                        out.write(buf)
        except Exception:
            if staged_path is not None:
                try:
                    staged_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
    finally:
        try:
            os.close(src_fd)
        except OSError:
            pass

    assert staged_path is not None  # noqa: S101  control flow above always sets

    return str(staged_path), digest.hexdigest()


def _validate_sandboxed_source_path(
    source_path: Any,
    *,
    uploads_dir: Any,
    max_size_bytes: int | None,
) -> str:
    """Validate ``source_path`` under the operator-controlled
    ``uploads_dir`` allowlist. Returns the **canonicalized** path
    string so callers can replace the request's value with one that
    can't be redirected by a later symlink swap (Codex M6 review
    #12 caught the TOCTOU: validate then read the original path
    let an attacker swap symlinks between check and use).

    Raises ``UnresolvableConfigError`` on:
    - Path containing any symlink (in the candidate or anywhere on
      the path to it). Symlinks are refused outright; the
      operator-controlled uploads_dir is the only sanctioned root,
      and binding through symlinks creates a TOCTOU surface that's
      hard to seal without file-handle plumbing.
    - Resolved path outside ``uploads_dir`` (parent traversal,
      absolute elsewhere).
    - File missing.
    - File size > ``max_size_bytes``.

    Pure validation — does NOT read file contents. Called from
    ``resolve_apply_args`` BEFORE the orchestrator opens any run
    so a bad path returns 4xx without DB mutation."""
    from pathlib import Path as _Path

    root = _Path(uploads_dir).resolve(strict=False)
    candidate = _Path(source_path)

    # Refuse symlinks anywhere on the candidate path. ``is_symlink``
    # checks just the leaf; walk the parents too to catch
    # ``uploads_dir/symlink_subdir/file.csv``-style escapes.
    for component in [candidate] + list(candidate.parents):
        try:
            if component.exists() and component.is_symlink():
                raise UnresolvableConfigError(
                    f"sources.population.params.source_path {source_path!r} "
                    f"traverses a symlink at {component!s}; symlinks are "
                    "rejected by the uploads sandbox to close the "
                    "validate-vs-read TOCTOU window."
                )
        except OSError as exc:
            raise UnresolvableConfigError(
                f"could not stat {component!s}: {exc}"
            ) from exc

    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise UnresolvableConfigError(
            f"sources.population.params.source_path {source_path!r} does not exist"
        ) from exc
    except OSError as exc:
        raise UnresolvableConfigError(
            f"sources.population.params.source_path {source_path!r} "
            f"could not be resolved: {exc}"
        ) from exc

    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise UnresolvableConfigError(
            f"sources.population.params.source_path resolves to "
            f"{resolved!s} which is outside the configured uploads "
            f"directory ({root!s}). Place the file under the uploads "
            f"directory or set DeploymentConfig.storage.uploads_dir "
            f"to a parent."
        ) from exc

    if max_size_bytes is not None:
        try:
            size = resolved.stat().st_size
        except OSError as exc:
            raise UnresolvableConfigError(
                f"could not stat {resolved!s}: {exc}"
            ) from exc
        if size > max_size_bytes:
            raise UnresolvableConfigError(
                f"sources.population.params.source_path is "
                f"{size:_} bytes; max permitted is {max_size_bytes:_}."
            )

    return str(resolved)


_CITATION_FALLBACK = {
    "title": "auto-registered",
    "attribution": "auto-registered",
    "license": "CC0-1.0",
    "citations": ["auto-registered"],
}


def validate_static_apply_config(
    project_config: ProjectConfig,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, str | None]:
    """Backend-free apply-config validation. Run BEFORE
    ``save_intent`` / ``open_project_backend`` so a rejected config
    doesn't create a stranded project DB on disk (Codex M6 review
    #13). Returns ``(canonical_pop_params, canonical_osm_params,
    content_sha256)``:

    - ``canonical_pop_params``: the population params dict with
      ``source_path`` replaced by a staged copy when ``uploads_dir``
      is set.
    - ``canonical_osm_params``: same shape for the OSM source slot
      when ``ProjectSources.osm`` is set AND its params include
      ``source_path`` (Mode A — operator-supplied PBF). ``None`` when
      OSM isn't configured or auto-fetch (Mode B) is in use. Closes
      the same TOCTOU + symlink-escape window for the OSM PBF that
      the population sandbox closes for the raster (M10.7.1 review).
    - ``content_sha256``: SHA-256 of the staged-file bytes when
      ``uploads_dir`` is set, ``None`` otherwise. When BOTH the pop
      raster and OSM PBF are staged, the returned sha256 covers the
      concatenated `(pop_sha256, osm_sha256)` pair so the apply
      identity changes if EITHER source's bytes change.

    Raises ``UnresolvableConfigError`` on any v1-unsupported config
    shape or sandbox violation."""
    from ghsci.settings.region import RegionFromFile

    if not isinstance(project_config.region, RegionFromBounds | RegionFromFile):
        raise UnresolvableConfigError(
            "v1 apply supports region: kind in {bounds, file}; "
            f"got kind={project_config.region.kind!r}. kind='place' lands "
            "alongside the geocoder integration."
        )
    # Note: antimeridian-crossing bboxes (west > east) are rejected
    # at ProjectConfig construction time by RegionFromBounds's
    # Pydantic validator — no resolver-level guard needed. For
    # transpacific regions, operators use region.kind='file' with a
    # polygon that wraps the antimeridian via valid GeoJSON.
    pop_params = dict(project_config.sources.population.params)
    if "source_path" not in pop_params:
        raise UnresolvableConfigError(
            "v1 apply requires sources.population.params.source_path "
            "(local CSV); the HTTP-fetch raster path lands with the "
            "rasterio toolchain."
        )
    osm_params: dict[str, Any] | None = None
    if project_config.sources.osm is not None:
        osm_params = dict(project_config.sources.osm.params)

    pop_sha256: str | None = None
    osm_sha256: str | None = None
    if uploads_dir is not None:
        if staging_dir is None:
            raise UnresolvableConfigError(
                "uploads_dir is set but staging_dir is not — cannot "
                "stage source_path safely."
            )
        staged_pop, pop_sha256 = _stage_source_file(
            pop_params["source_path"],
            uploads_dir=uploads_dir,
            staging_dir=staging_dir,
            max_size_bytes=uploads_max_size_bytes,
        )
        pop_params["source_path"] = staged_pop

        # Stage the OSM PBF too if Mode A is in use. Mode B (auto-
        # fetch via aoi_bbox) doesn't have a local file to sandbox.
        if osm_params is not None and "source_path" in osm_params:
            staged_osm, osm_sha256 = _stage_source_file(
                osm_params["source_path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                max_size_bytes=uploads_max_size_bytes,
            )
            osm_params["source_path"] = staged_osm

    # Compose content_sha256 so the apply identity changes if either
    # source's bytes change.
    #
    # Backward-compat shape: when no OSM staging happens (the only
    # case before M10.7.1), ``content_sha256`` is exactly the
    # population file's sha256 — preserving the upstream
    # ``_apply_identity = sha256(config_hash + content_sha256)``
    # contract. When OSM IS staged, fold both hashes into a combined
    # sha256 of ``"pop_sha256|osm_sha256"`` so any byte change in
    # either source invalidates the identity.
    content_sha256: str | None = None
    if pop_sha256 is not None and osm_sha256 is None:
        content_sha256 = pop_sha256  # backward-compat path
    elif pop_sha256 is not None or osm_sha256 is not None:
        import hashlib

        h = hashlib.sha256()
        h.update((pop_sha256 or "").encode())
        h.update(b"|")
        h.update((osm_sha256 or "").encode())
        content_sha256 = h.hexdigest()

    return pop_params, osm_params, content_sha256


def resolve_apply_args(
    project_config: ProjectConfig,
    project_backend: Any,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
    canonical_pop_params: dict[str, Any] | None = None,
    canonical_osm_params: dict[str, Any] | None = None,
) -> ResolvedApplyArgs:
    """Map a project config to orchestrator arguments.

    Side effects (idempotent — relies on each repository's
    register_or_get / upsert semantics):

    - Upserts ``feature_type`` rows for ``region`` and ``grid_cell``.
    - Registers ``data_source`` rows for the loader chain.

    Path-sandbox parameters (Codex M6 review #11): when
    ``uploads_dir`` is provided, every client-supplied file path
    in the project config (currently ``sources.population.params.
    source_path``) is validated to resolve under that directory.
    Symlink escapes, parent traversal (``..``), and files larger
    than ``uploads_max_size_bytes`` are rejected with
    ``UnresolvableConfigError``. When ``uploads_dir`` is ``None``
    (dev / tests) no restriction applies. Production deployments
    set both via ``DeploymentConfig.storage.uploads_dir`` /
    ``uploads_max_size_bytes``.
    """
    # Static validation is now factored out; callers can run it
    # BEFORE save_intent + open_project_backend to avoid orphan
    # project DBs on rejected requests. If the caller didn't run
    # the static validation (e.g., direct unit tests), fall through
    # to it here.
    if canonical_pop_params is None:
        pop_params, osm_params_canonical, _ = validate_static_apply_config(
            project_config,
            uploads_dir=uploads_dir,
            uploads_max_size_bytes=uploads_max_size_bytes,
            staging_dir=staging_dir,
        )
    else:
        pop_params = canonical_pop_params
        # When the API caller pre-validated, it owns OSM staging too
        # and passes the canonical osm_params via the new optional kwarg.
        osm_params_canonical = canonical_osm_params
    # ``validate_static_apply_config`` enforced ``isinstance(region,
    # RegionFromBounds | RegionFromFile)`` above; the assert narrows
    # the type for mypy without re-running the validation. Build the
    # region-loader params dict at the bottom based on which kind we
    # got — the rest of the resolver doesn't care.
    from ghsci.settings.region import RegionFromFile as _RegionFromFile

    assert isinstance(project_config.region, RegionFromBounds | _RegionFromFile)

    region_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    grid_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    # OSM-chain feature types (network + accessibility chain) are
    # deferred to the OSM block below — they're only meaningful when
    # the chain runs. Registering them unconditionally polluted the
    # catalog for population-only projects. Code-reviewer M10.7
    # cumulative finding I2 (round-2 extended `network` here too).
    network_ftype: Any | None = None
    sample_point_ftype: Any | None = None
    poi_ftype: Any | None = None
    open_space_ftype: Any | None = None
    pt_stop_ftype: Any | None = None

    region_src = project_backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        # ``integration_role`` here is the data-source CATEGORY in the
        # catalog (urban_region | population | osm | …), distinct from
        # the loader's spec.integration_role (which routes the source
        # through the loader DAG). RegionLoader's spec uses "region"
        # — the catalog row stays "urban_region" for category purposes.
        integration_role="urban_region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION_FALLBACK,
    )
    # Single raster source — RasterGridLoader emits both grid_cell
    # features (geometry = pixel polygon) and per-pixel observations.
    # No separate grid source needed: the raster IS the grid.
    # Catalog category remains "population"; the loader DAG routes it
    # via spec.integration_role="raster_grid".
    raster_grid_src = project_backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader=project_config.sources.population.loader,
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": project_config.sources.population.metadata.title
            if project_config.sources.population.metadata
            else "GHS-POP",
            "attribution": project_config.sources.population.metadata.attribution
            if project_config.sources.population.metadata
            else "© JRC",
            "license": project_config.sources.population.metadata.license
            if project_config.sources.population.metadata
            else "CC-BY-4.0",
            "citations": project_config.sources.population.metadata.citations
            if project_config.sources.population.metadata
            else ["GHS-POP"],
        },
    )

    # Drop legacy GridLoader-only knobs from pop_params before
    # forwarding to RasterGridLoader (which uses cells = pixels and
    # has no `cell_size_deg` concept). Silently ignored to keep
    # existing project configs migrating without errors.
    pop_params.pop("cell_size_deg", None)

    # Build RasterGridLoaderParams-shaped dict from pop_params plus
    # the registered grid_cell feature type id (the loader needs it
    # to stamp emitted grid_cell features).
    #
    # POPULATION CONTRACT DEFAULTS (Codex M10.6.4 round-2 finding #2):
    # The population slot must produce observations under
    # ``population_total`` / ``people`` so downstream indicators
    # (population_per_sqkm, pop_pct_access_*, pop_walkability) can
    # consume them. RasterGridLoader's general-purpose defaults
    # (``raster_value`` / ``raster_unit``) would silently break this
    # contract for configs that omit ``attribute_key``. Apply
    # population defaults FIRST, then merge user pop_params so
    # operator overrides still win.
    raster_grid_params = {
        "feature_type_id": str(grid_ftype.id),
        "attribute_key": "population_total",
        "unit": "people",
        **pop_params,  # source_path + any operator overrides
    }

    # Build RegionLoaderParams-shaped dict from the project config's
    # region definition. Two alternative shapes:
    #   - kind="bounds": bbox passthrough (modern default)
    #   - kind="file":   region_file dict pointing at a polygon file
    # Plus an optional urban_clip from ProjectSources.urban_region —
    # when set, the resolver wires its params (polygon_path, layer,
    # where) as the RegionLoader's urban_clip spec. This reproduces
    # legacy v0's ``urban_intersection: true`` semantics without
    # needing to bypass the orchestrator.
    region_params: dict[str, Any] = {
        "feature_type_id": str(region_ftype.id),
    }
    if isinstance(project_config.region, RegionFromBounds):
        region_params["kind"] = "bounds"
        region_params["bbox"] = project_config.region.bbox
    else:
        assert isinstance(project_config.region, _RegionFromFile)
        region_params["kind"] = "file"
        region_params["region_file"] = {
            "polygon_path": str(project_config.region.path),
            "layer": project_config.region.layer,
            "where": project_config.region.where,
        }

    urban_region_sel = project_config.sources.urban_region
    if urban_region_sel is not None and urban_region_sel.params:
        urban_params = dict(urban_region_sel.params)
        polygon_path = urban_params.pop("polygon_path", None)
        if polygon_path is not None:
            region_params["urban_clip"] = {
                "polygon_path": str(polygon_path),
                "layer": urban_params.pop("layer", None),
                "where": urban_params.pop("where", None),
            }

    loader_classes: list[type] = [RegionLoader, RasterGridLoader]
    sources_dict: dict[str, Any] = {
        "region": region_src.id,
        "raster_grid": raster_grid_src.id,
    }
    params_by_role = {
        "region": region_params,
        "raster_grid": raster_grid_params,
    }

    # ---- M10.7.1: Optional OSM + Network chain --------------------
    # When ProjectSources.osm is configured, extend the chain with
    # OsmLoader + NetworkLoader. NetworkLoader's spec declares
    # upstream_loaders=["region", "osm"] so the build_apply_dag step
    # in the orchestrator wires the right ordering.
    if project_config.sources.osm is not None:
        from ghsci.loaders.builtins.network import NetworkLoader
        from ghsci.loaders.builtins.osm import OsmLoader

        # Network sentinel feature type — only registered when the OSM
        # chain runs (round-2 I2 extension).
        network_ftype = project_backend.feature_type.upsert_feature_type(
            type_slug="network",
            name="Pedestrian Network",
            geometry_family="polygon",
        )

        osm_src = project_backend.source_catalog.register_or_get_source(
            slot_name="osm",
            provider="OpenStreetMap",
            storage_type="vector",
            integration_role="osm",
            loader=project_config.sources.osm.loader,
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": project_config.sources.osm.metadata.title
                if project_config.sources.osm.metadata
                else "OpenStreetMap",
                "attribution": project_config.sources.osm.metadata.attribution
                if project_config.sources.osm.metadata
                else "© OpenStreetMap contributors",
                "license": project_config.sources.osm.metadata.license
                if project_config.sources.osm.metadata
                else "ODbL",
                "citations": project_config.sources.osm.metadata.citations
                if project_config.sources.osm.metadata
                else ["OpenStreetMap"],
            },
        )
        # NetworkLoader is fully derived (provider="derived"); we
        # still register a slot so its upstream_loaders=["region",
        # "osm"] declaration resolves and lineage records the
        # source. Catalog row uses integration_role="custom" since
        # there's no first-class "network" category in the enum.
        network_src = project_backend.source_catalog.register_or_get_source(
            slot_name="network",
            provider="derived",
            storage_type="vector",
            integration_role="custom",
            loader="network",
            upstream_version="v1",
            preset_id=None,
            citation=_CITATION_FALLBACK,
        )

        loader_classes.extend([OsmLoader, NetworkLoader])
        sources_dict["osm"] = osm_src.id
        sources_dict["network"] = network_src.id

        # Forward operator-supplied OSM params. When uploads_dir is
        # set, ``validate_static_apply_config`` has already staged the
        # PBF and replaced the source_path; ``osm_params_canonical``
        # carries the staged path. Otherwise (dev mode, no sandbox)
        # forward verbatim. OsmLoader accepts source_path (Mode A) OR
        # aoi_bbox (Mode B); the operator picks. If neither is set
        # the loader's validator raises with a clear message — that's
        # the right place to surface configuration errors.
        params_by_role["osm"] = (
            dict(osm_params_canonical)
            if osm_params_canonical is not None
            else dict(project_config.sources.osm.params)
        )

        # NetworkLoader: feature_type_id of the network sentinel +
        # whatever per-instance knobs the operator set. Defaults are
        # legacy-compatible (network_type="walking", retain_all=False,
        # intersection_tolerance_m=10.0) — see LOADER_CONFIGURATION.md.
        params_by_role["network"] = {
            "feature_type_id": str(network_ftype.id),
        }

        # ---- M10.7.2: SamplePoint + POI + OpenSpace + Accessibility
        # Continue building the OSM-dependent chain inside the same
        # guard. AccessibilityLoader's ``upstream_loaders`` declaration
        # covers Region, Network, SamplePoint, POI, OpenSpace,
        # raster_grid (and gtfs as optional); the runner's topological
        # sort orders them correctly.
        from ghsci.indicators.builtins.walkability_benchmark import (
            bootstrap_walkability_benchmark,
        )
        from ghsci.loaders.builtins.accessibility import AccessibilityLoader
        from ghsci.loaders.builtins.open_space import OpenSpaceLoader
        from ghsci.loaders.builtins.poi import PoiLoader
        from ghsci.loaders.builtins.sample_point import SamplePointLoader

        # Register accessibility-chain feature types only when the
        # chain is wired (M10.7 review I2). Idempotent upserts.
        sample_point_ftype = project_backend.feature_type.upsert_feature_type(
            type_slug="sample_point",
            name="Sample Point",
            geometry_family="point",
        )
        poi_ftype = project_backend.feature_type.upsert_feature_type(
            type_slug="poi",
            name="Point of Interest",
            geometry_family="point",
        )
        open_space_ftype = project_backend.feature_type.upsert_feature_type(
            type_slug="open_space",
            name="Public Open Space",
            geometry_family="polygon",
        )
        pt_stop_ftype = project_backend.feature_type.upsert_feature_type(
            type_slug="pt_stop",
            name="Public Transit Stop",
            geometry_family="point",
        )
        # Layer A walkability benchmark — required input for
        # sp_walkability_index and the downstream pop_walkability
        # chain. Moved here from the unconditional pre-OSM section
        # so population-only projects don't accumulate one source +
        # one feature + 6 observations they never consume.
        bootstrap_walkability_benchmark(project_backend)

        accessibility_chain_loaders: list[type] = [
            SamplePointLoader,
            PoiLoader,
            OpenSpaceLoader,
            AccessibilityLoader,
        ]
        accessibility_chain_slots = {
            "sample_points": "sample_points",
            "poi": "poi",
            "open_space": "open_space",
            "accessibility": "accessibility",
        }

        for slot in accessibility_chain_slots:
            src_row = project_backend.source_catalog.register_or_get_source(
                slot_name=slot,
                provider="derived",
                storage_type="vector",
                # No first-class enum entry for these derived loaders;
                # they are project-derived chain links downstream of
                # OSM. Catalog category "custom" is the correct bucket.
                integration_role="custom",
                loader=slot,
                upstream_version="v1",
                preset_id=None,
                citation=_CITATION_FALLBACK,
            )
            sources_dict[slot] = src_row.id

        loader_classes.extend(accessibility_chain_loaders)

        params_by_role["sample_points"] = {
            "feature_type_id": str(sample_point_ftype.id),
            "grid_crs": "EPSG:4326",  # RasterGridLoader stores cells in 4326
        }
        params_by_role["poi"] = {"feature_type_id": str(poi_ftype.id)}
        params_by_role["open_space"] = {"feature_type_id": str(open_space_ftype.id)}
        # CRS invariant (v1): every upstream loader wired into the
        # accessibility chain emits features in EPSG:4326. This is
        # pinned by each loader's emit path — PoiLoader / OpenSpaceLoader
        # read OsmLoader's standardized GeoParquet (4326 native);
        # GtfsLoader builds points from stop_lat/stop_lon (4326 by GTFS
        # spec); RasterGridLoader reprojects pixel polys back to 4326
        # via the `to_4326` helper before emit. The hardcoded 4326
        # params below are therefore safe in v1 (builtin loaders only);
        # a future contributor adding a non-4326 loader variant must
        # plumb its output_crs through to these params rather than
        # subclassing without updating the resolver.
        #
        # Family 2 density emission (M10.7.5). Activated unconditionally
        # whenever the accessibility chain is wired: every project that
        # runs accessibility benefits from the population + intersection
        # density observations that feed Family 2 indicators and the
        # walkability composites. ``pop_attribute_key="population_total"``
        # bridges RasterGridLoader's default attribute_key with
        # AccessibilityLoader's v2-default year-suffixed key — without
        # the override, density emission scans a key the loader chain
        # never wrote and silently emits zero observations.
        accessibility_params: dict[str, Any] = {
            "poi_crs": "EPSG:4326",
            "open_space_crs": "EPSG:4326",
            "gtfs_crs": "EPSG:4326",
            "target_year": project_config.target_year,
            "grid_cells_crs": "EPSG:4326",
            # Pull from raster_grid_params rather than hardcoding so an
            # operator who overrides RasterGridLoader's attribute_key
            # (e.g. for a non-GHS-POP raster) stays consistent end-to-
            # end and density doesn't silently emit zero.
            "pop_attribute_key": raster_grid_params["attribute_key"],
        }
        params_by_role["accessibility"] = accessibility_params

        # ---- M10.7.3: GtfsLoader ---------------------------------
        # When one or more GTFS feeds are configured, wire GtfsLoader
        # into the chain. Multi-feed regions (e.g. Hong Kong = MTR +
        # KMB + Citybus) aggregate at the feature level via stop_id
        # namespacing inside the loader; the resolver just collects the
        # paths. Loader-level knobs (representative_date, time_window,
        # threshold_class, route_types, agency_ids) are taken from the
        # FIRST entry's ``params`` — they describe the apply window, not
        # the individual feed, and the legacy operator convention is
        # "one window per region".
        if project_config.sources.gtfs:
            from ghsci.loaders.builtins.gtfs import GtfsLoader

            gtfs_entries = project_config.sources.gtfs
            feed_paths: list[str] = []
            for entry in gtfs_entries:
                path = entry.params.get("source_path")
                if not path:
                    raise UnresolvableConfigError(
                        "GTFS source entries must declare 'source_path' "
                        "(path to the GTFS .zip) in params",
                    )
                feed_paths.append(str(path))

            first = gtfs_entries[0]
            rep_date = first.params.get("representative_date")
            if not rep_date:
                raise UnresolvableConfigError(
                    "GTFS first source entry must declare "
                    "'representative_date' (YYYYMMDD) in params",
                )
            # v1 applies one apply-window per region across every feed
            # (legacy convention). If a later entry carries a divergent
            # representative_date, that's almost certainly an operator
            # mistake — silently dropping it would emit subtly wrong
            # headway statistics with no signal. Fail loud.
            for idx, entry in enumerate(gtfs_entries[1:], start=2):
                entry_date = entry.params.get("representative_date")
                # Require explicit agreement (missing == disagreement).
                # A non-first entry that simply omits the key looks
                # equivalent to "use entry #1's date by default" — but
                # the operator's intent is ambiguous; making it loud
                # forces them to either repeat the date (signalling
                # acknowledged uniformity) or surface the divergence.
                if entry_date != rep_date:
                    raise UnresolvableConfigError(
                        f"GTFS source entry #{idx} must declare "
                        f"representative_date={rep_date!r} (matching "
                        "entry #1). Omitting the key or using a "
                        "different date is rejected — v1 enforces one "
                        "apply window across all feeds.",
                    )

            gtfs_src = project_backend.source_catalog.register_or_get_source(
                slot_name="gtfs",
                provider="derived",
                storage_type="gtfs",
                # The catalog IntegrationRole enum has a real "gtfs"
                # entry — use it so lineage queries that filter on
                # role find this row.
                integration_role="gtfs",
                loader="gtfs",
                upstream_version="v1",
                preset_id=None,
                citation=(
                    {
                        "title": first.metadata.title,
                        "attribution": first.metadata.attribution,
                        "license": first.metadata.license,
                        "citations": list(first.metadata.citations),
                    }
                    if first.metadata is not None
                    else _CITATION_FALLBACK
                ),
            )
            sources_dict["gtfs"] = gtfs_src.id

            gtfs_params: dict[str, Any] = {
                "feature_type_id": str(pt_stop_ftype.id),
                "feed_paths": feed_paths,
                "representative_date": rep_date,
            }
            for optional_key in (
                "time_window",
                "threshold_class",
                "route_types",
                "agency_ids",
                "interpolate_stop_times",
                "legacy_no_direction_split",
            ):
                if optional_key in first.params:
                    gtfs_params[optional_key] = first.params[optional_key]
            params_by_role["gtfs"] = gtfs_params

            # Insert ahead of AccessibilityLoader so the runner's topo
            # sort sees the producer before the consumer. The optional-
            # upstream wiring (M10.7.2) means accessibility's
            # ``upstreams["gtfs"]`` lands populated, enabling the three
            # GTFS-derived destination categories (pt_gtfs_any,
            # pt_gtfs_freq_20, pt_gtfs_freq_30).
            if AccessibilityLoader not in loader_classes:
                # Invariant doc: today the enclosing OSM block always
                # appends AccessibilityLoader, so this can't fire. Guard
                # converts a future refactor's silent ValueError into a
                # typed config error pointing at the invariant.
                raise UnresolvableConfigError(
                    "GtfsLoader requires AccessibilityLoader to already "
                    "be in the loader chain; OSM must be configured when "
                    "GTFS is configured.",
                )
            loader_classes.insert(loader_classes.index(AccessibilityLoader), GtfsLoader)
        # End M10.7.3 ---------------------------------------------------

    return ResolvedApplyArgs(
        loader_classes=loader_classes,
        indicator_slugs=_resolve_schedulable_indicator_slugs(
            loader_classes=loader_classes,
            project_backend=project_backend,
            params_by_role=params_by_role,
        ),
        sources=sources_dict,
        params_by_role=params_by_role,
    )
