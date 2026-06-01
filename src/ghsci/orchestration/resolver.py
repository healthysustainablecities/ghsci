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
- ``params_by_role`` is built from ``ProjectConfig.region``
  (``bounds`` / ``file`` / ``place``) + ``SourceSelection.params``.

Anything outside this v1 envelope (scenario-overlay materialization
knobs) raises ``UnresolvableConfigError`` so the API surface returns a
400 with a clear "not yet supported" detail rather than silently
erroring mid-apply.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
    RegionLoader,
)
from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.region import RegionFromBounds
from ghsci.storage.errors import StorageError
from ghsci.storage.ids import DataSourceId


class UnresolvableConfigError(StorageError):
    """Raised when the project config can't be turned into an apply
    plan (e.g. an unsupported region kind, missing required params).
    v1's API surface maps this to RFC 9457 400 ``unresolvable_config``."""

    code = "unresolvable_config"


# Citation fallback for derived chain links that have no external
# upstream attribution (region, network, sample_points, poi,
# open_space, accessibility — all produced from the project's own
# inputs). Distinct from OSM/GTFS citations, which carry the
# upstream dataset's real attribution.
_CITATION_FALLBACK = {
    "title": "auto-registered",
    "attribution": "auto-registered",
    "license": "CC0-1.0",
    "citations": ["auto-registered"],
}


class ResolvedApplyArgs(BaseModel):
    """Output of ``resolve_apply_args``."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    loader_classes: list[type]
    indicator_slugs: list[str]
    sources: dict[str, DataSourceId]
    params_by_role: dict[str, dict[str, Any]]


class StaticApplyConfigResult(BaseModel):
    """Backend-free apply validation/canonicalization result."""

    model_config = ConfigDict(extra="forbid")

    canonical_pop_params: dict[str, Any]
    canonical_osm_params: dict[str, Any] | None = None
    canonical_region_params: dict[str, Any] | None = None
    content_sha256: str | None = None
    staged_paths: list[str] = Field(default_factory=list)


_SINGLE_FILE_VECTOR_EXTENSIONS = frozenset({".fgb", ".geojson", ".gpkg", ".json"})


def _ensure_single_file_vector_upload(path: Any, *, field_label: str) -> None:
    """Production uploads mode supports single-file vector datasets only."""
    from pathlib import Path as _Path

    suffix = _Path(path).suffix.lower()
    if suffix not in _SINGLE_FILE_VECTOR_EXTENSIONS:
        allowed = ", ".join(sorted(_SINGLE_FILE_VECTOR_EXTENSIONS))
        raise UnresolvableConfigError(
            f"{field_label} uses {suffix or 'no'} extension; production uploads "
            f"mode accepts single-file vector formats only ({allowed}). Convert "
            "Shapefile/sidecar datasets to GeoPackage before upload."
        )


def _combine_content_hashes(parts: list[tuple[str, str | None]]) -> str | None:
    present = [(name, digest) for name, digest in parts if digest is not None]
    if not present:
        return None
    if len(present) == 1 and present[0][0] == "population":
        # Preserve the existing one-file identity shape for the common path.
        return present[0][1]

    import hashlib
    import json

    material = json.dumps(present, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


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
            # Loaders whose emitted observation keys depend on params
            # beyond a single ``attribute_key`` expose a
            # ``dynamic_observation_keys(params)`` classmethod. Example:
            # AccessibilityLoader's density keys embed the configured
            # ``density_buffer_m`` (``population_within_<buffer>m_...``), so a
            # non-default buffer would otherwise make the planner believe no
            # loader produces them and silently schedule zero Family-2/3
            # density indicators.
            dynamic_keys_fn = getattr(cls, "dynamic_observation_keys", None)
            if callable(dynamic_keys_fn):
                produced_observation_keys.update(dynamic_keys_fn(instance_params))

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
                # Presence probe only — fetch one row, not the whole table.
                # The DuckDB adapter otherwise fetchall()s and materializes
                # every matching ObservationRow just for this bool().
                limit=1,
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
    field_label: str = "sources.population.params.source_path",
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
                f"{field_label} resolves outside "
                f"the configured uploads directory ({root!s})."
            ) from exc

    parts = relative.parts
    if not parts:
        raise UnresolvableConfigError(
            f"{field_label} resolves to the "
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
                f"{field_label} "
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
                    f"{field_label} "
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
                    f"{field_label} {source_path!r} does not exist"
                ) from exc
            except OSError as exc:
                if exc.errno in (40, 62):
                    raise UnresolvableConfigError(
                        f"{field_label} "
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
                f"{field_label} is not a regular "
                f"file (mode {oct(stat_result.st_mode)}); the uploads "
                f"sandbox accepts regular files only."
            )
        if max_size_bytes is not None and stat_result.st_size > max_size_bytes:
            raise UnresolvableConfigError(
                f"{field_label} is "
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


def validate_static_apply_config(
    project_config: ProjectConfig,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
) -> StaticApplyConfigResult:
    """Backend-free apply-config validation. Run BEFORE
    ``save_intent`` / ``open_project_backend`` so a rejected config
    doesn't create a stranded project DB on disk (Codex M6 review
    #13). Returns a named result with canonical source params, staged paths,
    and a content hash for upload-mode identity checks:

    - ``canonical_pop_params``: the population params dict with
      ``source_path`` replaced by a staged copy when ``uploads_dir``
      is set.
    - ``canonical_osm_params``: same shape for the OSM source slot
      when ``ProjectSources.osm`` is set AND its params include
      ``source_path`` (Mode A — operator-supplied PBF). ``None`` when
      OSM isn't configured or auto-fetch (Mode B) is in use. Closes
      the same TOCTOU + symlink-escape window for the OSM PBF that
      the population sandbox closes for the raster (M10.7.1 review).
    - ``canonical_region_params``: region file params with ``source_crs``
      filled and ``path`` replaced by a staged copy in uploads mode.
    - ``content_sha256``: SHA-256 identity material for staged bytes when
      ``uploads_dir`` is set, ``None`` otherwise. Population, OSM, and
      region-file hashes all contribute when present so the apply identity
      changes if any staged source's bytes change.

    Raises ``UnresolvableConfigError`` on any v1-unsupported config
    shape or sandbox violation."""
    from ghsci.settings.region import (
        RegionFromFile,
        RegionFromGeoJSON,
        RegionFromPlace,
        RegionFromWKT,
    )

    if not isinstance(
        project_config.region,
        RegionFromBounds
        | RegionFromFile
        | RegionFromPlace
        | RegionFromWKT
        | RegionFromGeoJSON,
    ):
        raise UnresolvableConfigError(
            "v1 apply supports region: kind in {bounds, file, place, wkt, geojson}; "
            f"got kind={project_config.region.kind!r}."
        )
    # Note: antimeridian-crossing bboxes (west > east) are rejected
    # at ProjectConfig construction time by RegionFromBounds's
    # Pydantic validator — no resolver-level guard needed. For
    # transpacific regions, operators use region.kind='file' with a
    # polygon that wraps the antimeridian via valid GeoJSON.
    if (
        isinstance(project_config.region, RegionFromPlace)
        and project_config.region.osm_type is None
    ):
        raise UnresolvableConfigError(
            "v1 apply requires region.kind='place' to pin osm_type and osm_id "
            "for reproducible boundary resolution. Use ROI/place lookup for "
            "exploration, then save the resolved OSM identity in project config."
        )
    pop_params = dict(project_config.sources.population.params)
    if "source_path" not in pop_params:
        raise UnresolvableConfigError(
            "v1 apply requires sources.population.params.source_path "
            "(local raster); the HTTP-fetch raster path lands with the "
            "rasterio toolchain."
        )
    osm_params: dict[str, Any] | None = None
    if project_config.sources.osm is not None:
        osm_params = dict(project_config.sources.osm.params)

    region_params: dict[str, Any] | None = None
    if isinstance(project_config.region, RegionFromFile):
        region_params = project_config.region.model_dump(
            mode="json", exclude={"kind"}, exclude_none=True
        )
        if "source_crs" not in region_params:
            default_source_crs = project_config.default_source_crs
            region_params["source_crs"] = (
                default_source_crs.id if default_source_crs is not None else "EPSG:4326"
            )

    pop_sha256: str | None = None
    osm_sha256: str | None = None
    region_sha256: str | None = None
    staged_paths: list[str] = []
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
        staged_paths.append(staged_pop)

        # Stage the OSM PBF too if Mode A is in use. Mode B (auto-
        # fetch via aoi_bbox) doesn't have a local file to sandbox.
        if osm_params is not None and "source_path" in osm_params:
            staged_osm, osm_sha256 = _stage_source_file(
                osm_params["source_path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                field_label="sources.osm.params.source_path",
                max_size_bytes=uploads_max_size_bytes,
            )
            osm_params["source_path"] = staged_osm
            staged_paths.append(staged_osm)

        if region_params is not None:
            _ensure_single_file_vector_upload(
                region_params["path"], field_label="region.path"
            )
            staged_region, region_sha256 = _stage_source_file(
                region_params["path"],
                uploads_dir=uploads_dir,
                staging_dir=staging_dir,
                field_label="region.path",
                max_size_bytes=uploads_max_size_bytes,
            )
            region_params["path"] = staged_region
            staged_paths.append(staged_region)

    content_sha256 = _combine_content_hashes(
        [
            ("population", pop_sha256),
            ("osm", osm_sha256),
            ("region", region_sha256),
        ]
    )

    return StaticApplyConfigResult(
        canonical_pop_params=pop_params,
        canonical_osm_params=osm_params,
        canonical_region_params=region_params,
        content_sha256=content_sha256,
        staged_paths=staged_paths,
    )


def _wire_osm_chain(
    *,
    project_config: ProjectConfig,
    project_backend: Any,
    loader_classes: list[type],
    sources_dict: dict[str, DataSourceId],
    params_by_role: dict[str, dict[str, Any]],
    raster_grid_params: dict[str, Any],
    osm_params_canonical: dict[str, Any] | None,
) -> None:
    """Wire the OSM-dependent loader chain into the resolver's
    accumulators when ``project_config.sources.osm`` is configured.

    Extracted from ``resolve_apply_args`` so the 300-LOC OSM-chain
    block has its own audit boundary; the resolver's primary
    responsibility (mapping ProjectConfig to ResolvedApplyArgs) stays
    legible. The function mutates ``loader_classes``, ``sources_dict``
    and ``params_by_role`` in place — that matches the surrounding
    accumulator pattern and avoids a return-value contortion for a
    function whose sole caller is the resolver.

    No-op when ``project_config.sources.osm is None``.

    Side effects:

    - Upserts feature types: network, sample_point, poi, open_space,
      pt_stop. Idempotent.
    - Bootstraps the Layer A walkability benchmark observations.
    - Registers source-catalog rows for osm, network, sample_points,
      poi, open_space, accessibility, and (when configured) gtfs.
    - Extends ``loader_classes`` with OsmLoader, NetworkLoader,
      SamplePointLoader, PoiLoader, OpenSpaceLoader, AccessibilityLoader
      and (when configured) GtfsLoader (inserted ahead of
      AccessibilityLoader).
    - Populates ``params_by_role`` for every wired loader.

    Raises ``UnresolvableConfigError`` on GTFS config errors
    (missing source_path, missing or divergent representative_date)
    and on the AccessibilityLoader-missing invariant guard.
    """
    if project_config.sources.osm is None:
        return

    # Acquisition loaders read the buffered region when a buffer is configured
    # (RegionLoader emits ``project_region_buffered``); otherwise the unbuffered
    # analysis region. RasterGridLoader (population grid / analysis) always
    # stays on the unbuffered ``project_region``.
    acquisition_region_record_ref = (
        REGION_BUFFERED_SOURCE_RECORD_REF
        if project_config.region_buffer_m > 0
        else REGION_SOURCE_RECORD_REF
    )

    from ghsci.indicators.builtins.walkability_benchmark import (
        bootstrap_walkability_benchmark,
    )
    from ghsci.loaders.builtins.accessibility import AccessibilityLoader
    from ghsci.loaders.builtins.network import NetworkLoader
    from ghsci.loaders.builtins.open_space import OpenSpaceLoader
    from ghsci.loaders.builtins.osm import OsmLoader
    from ghsci.loaders.builtins.poi import PoiLoader
    from ghsci.loaders.builtins.sample_point import SamplePointLoader

    # ---- Feature types (round-2 I2: only when chain runs) ---------
    network_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="network",
        name="Pedestrian Network",
        geometry_family="polygon",
    )
    sample_point_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Sample Point",
        geometry_family="point",
        # Required so the worker can perform direct containment
        # grouping for Family-2-gc / Family-4 (grid roll-ups)
        # indicators — without it, ``IndicatorResultInput(grouped_by=
        # 'grid_cell')`` on a sample_point-grain upstream raises
        # "transitive grouping is not supported".
        parent_type_slug="grid_cell",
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

    # Layer A walkability benchmark: required input for
    # sp_walkability_index → pop_walkability chain.
    bootstrap_walkability_benchmark(project_backend)

    # ---- OSM + Network registrations (M10.7.1) --------------------
    osm_meta = project_config.sources.osm.metadata
    osm_src = project_backend.source_catalog.register_or_get_source(
        slot_name="osm",
        provider="OpenStreetMap",
        storage_type="vector",
        integration_role="osm",
        loader=project_config.sources.osm.loader,
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": osm_meta.title if osm_meta else "OpenStreetMap",
            "attribution": osm_meta.attribution
            if osm_meta
            else "© OpenStreetMap contributors",
            "license": osm_meta.license if osm_meta else "ODbL",
            "citations": osm_meta.citations if osm_meta else ["OpenStreetMap"],
        },
    )
    # NetworkLoader is fully derived; we register the slot so its
    # upstream_loaders declaration resolves and lineage records the
    # source. Role "custom" because the catalog enum has no
    # first-class "network" entry — separate migration.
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

    # Forward operator-supplied OSM params. When uploads_dir is set,
    # ``validate_static_apply_config`` has already staged the PBF and
    # replaced the source_path via ``osm_params_canonical``.
    params_by_role["osm"] = (
        dict(osm_params_canonical)
        if osm_params_canonical is not None
        else dict(project_config.sources.osm.params)
    )
    # When a buffer is configured and the region is a plan-time-known bbox, the
    # auto-fetched PBF must cover the *buffered* region or the buffered network
    # would be truncated at the bbox edge. Widen the OSM ``aoi_bbox`` to the
    # buffered bbox (operator-supplied aoi_bbox wins). For place/file regions the
    # bbox is only known at run time, so aoi_bbox stays operator-supplied there.
    if (
        project_config.region_buffer_m > 0
        and isinstance(project_config.region, RegionFromBounds)
        and params_by_role["osm"].get("aoi_bbox") is None
    ):
        import shapely.geometry  # type: ignore[import-untyped]

        from ghsci.roi._geometry import buffer_polygon

        buffered_aoi = buffer_polygon(
            shapely.geometry.box(*project_config.region.bbox),
            project_config.region_buffer_m,
            crs=project_config.metric_crs.id,
        )
        params_by_role["osm"]["aoi_bbox"] = list(buffered_aoi.bounds)

    network_params: dict[str, Any] = {
        "feature_type_id": str(network_ftype.id),
        "region_record_ref": acquisition_region_record_ref,
    }
    # Legacy-parity escape hatch: ProjectSources.network_overrides
    # forwards NetworkLoaderParams field overrides. Most common use:
    # {"intersection_tolerance_m": None} to skip osmnx.consolidate_intersections
    # (matches legacy GHSCI v0 default; avoids the v2 rebuild_graph=True
    # synthesized-edge regression that the cc2200c edge-repair commit
    # works around).
    overrides = dict(project_config.sources.network_overrides or {})
    # feature_type_id is owned by the resolver — refuse to let operators
    # override it (would corrupt feature-type lineage).
    overrides.pop("feature_type_id", None)
    network_params.update(overrides)
    params_by_role["network"] = network_params

    # ---- Accessibility chain (M10.7.2) ----------------------------
    accessibility_chain_loaders: list[type] = [
        SamplePointLoader,
        PoiLoader,
        OpenSpaceLoader,
        AccessibilityLoader,
    ]
    accessibility_chain_slots = (
        "sample_points",
        "poi",
        "open_space",
        "accessibility",
    )
    for slot in accessibility_chain_slots:
        src_row = project_backend.source_catalog.register_or_get_source(
            slot_name=slot,
            provider="derived",
            storage_type="vector",
            # No first-class enum entry for these derived chain links
            # downstream of OSM; "custom" is the documented bucket
            # until a future migration extends the IntegrationRole enum.
            integration_role="custom",
            loader=slot,
            upstream_version="v1",
            preset_id=None,
            citation=_CITATION_FALLBACK,
        )
        sources_dict[slot] = src_row.id
    loader_classes.extend(accessibility_chain_loaders)

    sample_points_params: dict[str, Any] = {
        "feature_type_id": str(sample_point_ftype.id),
        "grid_crs": "EPSG:4326",  # RasterGridLoader stores cells in 4326
        "region_record_ref": acquisition_region_record_ref,
    }
    # Operator-facing SamplePointLoaderParams overrides. Resolver-owned
    # keys (feature_type_id, grid_crs) cannot be overridden.
    sp_overrides = dict(project_config.sources.sample_points_overrides or {})
    for protected in ("feature_type_id", "grid_crs"):
        sp_overrides.pop(protected, None)
    sample_points_params.update(sp_overrides)
    params_by_role["sample_points"] = sample_points_params
    params_by_role["poi"] = {
        "feature_type_id": str(poi_ftype.id),
        "region_record_ref": acquisition_region_record_ref,
    }
    params_by_role["open_space"] = {
        "feature_type_id": str(open_space_ftype.id),
        "region_record_ref": acquisition_region_record_ref,
    }

    # CRS invariant (v1): every upstream loader emits in EPSG:4326.
    # Pinned by each loader's emit path. A future contributor adding
    # a non-4326 loader variant must plumb its output_crs through
    # these params rather than subclassing.
    #
    # Family 2 density emission (M10.7.5): unconditional whenever the
    # accessibility chain is wired. ``pop_attribute_key`` is pulled
    # from raster_grid_params so an operator override of
    # RasterGridLoader's attribute_key stays consistent end-to-end.
    accessibility_params: dict[str, Any] = {
        "poi_crs": "EPSG:4326",
        "open_space_crs": "EPSG:4326",
        "gtfs_crs": "EPSG:4326",
        "target_year": project_config.target_year,
        "grid_cells_crs": "EPSG:4326",
        "pop_attribute_key": raster_grid_params["attribute_key"],
    }
    # Operator-facing AccessibilityLoaderParams overrides. Mirror of
    # ProjectSources.network_overrides. Most operationally significant
    # is ``density_formula`` (default "network_buffer_sum"; set to
    # "unique_cell_mean" for legacy GHSCI v0 parity). CRS keys above
    # are owned by the resolver — refuse to let operators override
    # them (would corrupt cross-loader CRS alignment).
    _accessibility_protected = {
        "poi_crs",
        "open_space_crs",
        "gtfs_crs",
        "grid_cells_crs",
        "pop_attribute_key",
        "target_year",
    }
    a_overrides = dict(project_config.sources.accessibility_overrides or {})
    for protected_key in _accessibility_protected:
        a_overrides.pop(protected_key, None)
    accessibility_params.update(a_overrides)
    params_by_role["accessibility"] = accessibility_params

    # ---- GTFS (M10.7.3) -------------------------------------------
    if not project_config.sources.gtfs:
        return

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
    # v1 applies one apply-window per region across every feed.
    # Require explicit agreement on entries 2..N (a missing key is
    # treated as disagreement so the operator's intent is unambiguous).
    for idx, entry in enumerate(gtfs_entries[1:], start=2):
        entry_date = entry.params.get("representative_date")
        if entry_date != rep_date:
            raise UnresolvableConfigError(
                f"GTFS source entry #{idx} must declare "
                f"representative_date={rep_date!r} (matching entry "
                "#1). Omitting the key or using a different date is "
                "rejected — v1 enforces one apply window across all "
                "feeds.",
            )

    gtfs_src = project_backend.source_catalog.register_or_get_source(
        slot_name="gtfs",
        provider="derived",
        storage_type="gtfs",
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
        # GtfsLoader clips transit stops to the region polygon, so (like the
        # other acquisition loaders) it reads the buffered region when set.
        "region_record_ref": acquisition_region_record_ref,
    }
    # Apply-window knobs are taken from the FIRST entry's params —
    # they describe the apply window, not the individual feed (v1
    # uses one GtfsLoader invocation across every feed). Mirror the
    # representative_date posture: if entry #2..N carries a divergent
    # value for any of these keys, raise rather than silently use
    # entry #1's. Multi-operator cities (Hong Kong: MTR + KMB;
    # London: TfL + National Rail) would otherwise see only one
    # operator's threshold_class / route_types win without warning.
    _GTFS_APPLY_WINDOW_KNOBS = (
        "time_window",
        "threshold_class",
        "route_types",
        "agency_ids",
        "interpolate_stop_times",
        "legacy_no_direction_split",
    )
    for optional_key in _GTFS_APPLY_WINDOW_KNOBS:
        first_value = first.params.get(optional_key)
        if first_value is not None:
            gtfs_params[optional_key] = first_value
        # Cross-entry agreement check (round-4 review I2-extension).
        for idx, entry in enumerate(gtfs_entries[1:], start=2):
            entry_value = entry.params.get(optional_key)
            if entry_value is None and first_value is None:
                continue  # both omit — uniform
            if entry_value != first_value:
                raise UnresolvableConfigError(
                    f"GTFS source entry #{idx} declares "
                    f"{optional_key}={entry_value!r} but entry #1 "
                    f"declared {first_value!r}. v1 applies one window "
                    "across every feed — repeat the value on each "
                    "entry, or remove it from all entries.",
                )
    params_by_role["gtfs"] = gtfs_params

    # Insert GtfsLoader ahead of AccessibilityLoader (its consumer).
    # The invariant check is doc-only today (the OSM block above
    # always appends AccessibilityLoader); it converts a future
    # refactor's silent ValueError into a typed config error.
    if AccessibilityLoader not in loader_classes:
        raise UnresolvableConfigError(
            "GtfsLoader requires AccessibilityLoader to already be "
            "in the loader chain; OSM must be configured when GTFS "
            "is configured.",
        )
    loader_classes.insert(loader_classes.index(AccessibilityLoader), GtfsLoader)


def resolve_apply_args(
    project_config: ProjectConfig,
    project_backend: Any,
    *,
    uploads_dir: Any | None = None,
    uploads_max_size_bytes: int | None = None,
    staging_dir: Any | None = None,
    canonical_pop_params: dict[str, Any] | None = None,
    canonical_osm_params: dict[str, Any] | None = None,
    canonical_region_params: dict[str, Any] | None = None,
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
        static_result = validate_static_apply_config(
            project_config,
            uploads_dir=uploads_dir,
            uploads_max_size_bytes=uploads_max_size_bytes,
            staging_dir=staging_dir,
        )
        pop_params = static_result.canonical_pop_params
        osm_params_canonical = static_result.canonical_osm_params
        region_params_canonical = static_result.canonical_region_params
    else:
        pop_params = canonical_pop_params
        # When the API caller pre-validated, it owns OSM staging too
        # and passes canonical source params via the optional kwargs.
        osm_params_canonical = canonical_osm_params
        region_params_canonical = canonical_region_params
    # ``validate_static_apply_config`` enforced ``isinstance(region,
    # RegionFromBounds | RegionFromFile | RegionFromPlace | RegionFromWKT |
    # RegionFromGeoJSON)`` above; the
    # assert narrows the type for mypy without re-running the validation.
    # Build the region-loader params dict at the bottom based on which kind
    # we got — the rest of the resolver doesn't care.
    from ghsci.settings.region import RegionFromFile as _RegionFromFile
    from ghsci.settings.region import RegionFromGeoJSON as _RegionFromGeoJSON
    from ghsci.settings.region import RegionFromPlace as _RegionFromPlace
    from ghsci.settings.region import RegionFromWKT as _RegionFromWKT

    assert isinstance(
        project_config.region,
        RegionFromBounds
        | _RegionFromFile
        | _RegionFromPlace
        | _RegionFromWKT
        | _RegionFromGeoJSON,
    )

    region_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    grid_ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
        # Required so the worker can perform direct containment
        # grouping for Family-5 (city roll-ups: pop_*) indicators —
        # without it, ``IndicatorResultInput(grouped_by='region')``
        # on a grid_cell-grain upstream raises
        # "transitive grouping is not supported".
        parent_type_slug="region",
    )
    # OSM-chain feature types (network + accessibility chain) are
    # registered inside _wire_osm_chain — they're only meaningful
    # when the chain runs. Population-only projects keep a clean
    # catalog. Code-reviewer M10.7 cumulative finding I2.

    region_src = project_backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        # The data-source catalog CATEGORY for the project's region (AOI).
        integration_role="region",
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

    # Build RegionLoaderParams-shaped dict from the project config's region
    # definition (the project AOI). Each kind maps to a same-named source field
    # carrying its ghsci.roi spec; the settings DTO fields dump straight through.
    # (Legacy urban-centre intersection is done by pointing kind="file" at the
    # urban polygon with a `where` filter — no separate clip step.)
    region_params: dict[str, Any] = {
        "feature_type_id": str(region_ftype.id),
    }
    if isinstance(project_config.region, RegionFromBounds):
        region_params["kind"] = "bounds"
        region_params["bounds"] = {"bbox": list(project_config.region.bbox)}
    elif isinstance(project_config.region, _RegionFromFile):
        region_params["kind"] = "file"
        file_spec = (
            dict(region_params_canonical)
            if region_params_canonical is not None
            else project_config.region.model_dump(
                mode="json", exclude={"kind"}, exclude_none=True
            )
        )
        if "source_crs" not in file_spec:
            # Source CRS is an input interpretation hint for CRS-less files only.
            # It must stay separate from metric_crs, which is an operation CRS for
            # workflows that need projected coordinates.
            default_source_crs = project_config.default_source_crs
            file_spec["source_crs"] = (
                default_source_crs.id if default_source_crs is not None else "EPSG:4326"
            )
        region_params["file"] = file_spec
    elif isinstance(project_config.region, _RegionFromPlace):
        region_params["kind"] = "place"
        region_params["place"] = project_config.region.model_dump(
            mode="json", exclude={"kind"}
        )
    elif isinstance(project_config.region, _RegionFromWKT):
        region_params["kind"] = "wkt"
        region_params["wkt"] = project_config.region.model_dump(
            mode="json", exclude={"kind"}
        )
    else:
        assert isinstance(project_config.region, _RegionFromGeoJSON)
        region_params["kind"] = "geojson"
        region_params["geojson"] = project_config.region.model_dump(
            mode="json", exclude={"kind"}
        )

    # Edge-effect-mitigation buffer (legacy ``study_buffer``): when configured,
    # RegionLoader emits a second ``project_region_buffered`` feature (the
    # analysis region buffered by this distance in ``metric_crs``) that the
    # acquisition loaders select via ``region_record_ref`` (set in
    # ``_wire_osm_chain``). The analysis region stays unbuffered.
    if project_config.region_buffer_m > 0:
        region_params["region_buffer_m"] = project_config.region_buffer_m
        region_params["buffer_crs"] = project_config.metric_crs.id

    loader_classes: list[type] = [RegionLoader, RasterGridLoader]
    sources_dict: dict[str, Any] = {
        "region": region_src.id,
        "raster_grid": raster_grid_src.id,
    }
    params_by_role = {
        "region": region_params,
        "raster_grid": raster_grid_params,
    }

    # Wire OSM-dependent chain (OsmLoader, NetworkLoader, accessibility
    # chain, optional GtfsLoader) when sources.osm is configured.
    # Extracted into _wire_osm_chain so resolve_apply_args stays
    # focused on the population spine; the OSM chain is ~310 LOC and
    # has its own invariants (CRS, citation, GTFS sub-block) that
    # benefit from a single audit boundary. No-op when sources.osm
    # is None.
    _wire_osm_chain(
        project_config=project_config,
        project_backend=project_backend,
        loader_classes=loader_classes,
        sources_dict=sources_dict,
        params_by_role=params_by_role,
        raster_grid_params=raster_grid_params,
        osm_params_canonical=osm_params_canonical,
    )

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
