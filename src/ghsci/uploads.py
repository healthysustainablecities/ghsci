"""Client-supplied upload files: accepted formats + safe staging.

The single authoritative home for the logic shared by the apply path
(``orchestration.resolver``) and the API (``api.region_service``,
``api.upload_profiles``): the vector-format allowlist, the single-file
validation, and the TOCTOU-safe staging of an uploaded file into the API
process's trust boundary.

This is the domain layer — distinct from ``api/uploads.py`` (the HTTP route).
It imports only ``ghsci.storage.errors`` + stdlib (and rasterio or pyogrio,
when a file is checked), so any layer can depend on it without an import cycle.
"""

from __future__ import annotations

import errno
import json
import threading
from pathlib import Path
from typing import Any

from ghsci.storage.errors import UnresolvableConfigError

# Production uploads mode accepts single-file vector datasets only (no
# Shapefile/sidecar sets). The allowlist the upload gate and apply staging
# both read, so accepted formats can never disagree.
SINGLE_FILE_VECTOR_EXTENSIONS = frozenset({".fgb", ".geojson", ".gpkg", ".json"})
# A population raster is a GeoTIFF; only a file named as one is checked as one.
RASTER_EXTENSIONS = frozenset({".tif", ".tiff"})

# The settings section that supplies each source's file, by its field label. A
# refusal carries it as its error code, and the failure screen links there.
_SOURCE_ERROR_CODES = (
    ("region.", "region_source_invalid"),
    ("sources.population.", "population_source_invalid"),
    ("sources.osm.", "osm_source_invalid"),
    ("sources.gtfs[", "gtfs_source_invalid"),
    ("custom_areas.", "custom_areas_source_invalid"),
)


def source_error_context(field_label: str) -> dict[str, str]:
    """The ``context`` naming the source behind ``field_label`` (empty when
    the label names none)."""
    for prefix, code in _SOURCE_ERROR_CODES:
        if field_label.startswith(prefix):
            return {"error_code": code}
    return {}


def ensure_single_file_vector_upload(path: Any, *, field_label: str) -> None:
    """Production uploads mode supports single-file vector datasets only."""
    suffix = Path(path).suffix.lower()
    if suffix not in SINGLE_FILE_VECTOR_EXTENSIONS:
        allowed = ", ".join(sorted(SINGLE_FILE_VECTOR_EXTENSIONS))
        raise UnresolvableConfigError(
            f"{field_label} uses {suffix or 'no'} extension; production uploads "
            f"mode accepts single-file vector formats only ({allowed}). Convert "
            "Shapefile/sidecar datasets to GeoPackage before upload.",
            context=source_error_context(field_label),
        )


def ensure_raster_upload(path: Any, *, field_label: str) -> None:
    """A population source must be named as a GeoTIFF: the name is what gets its
    content checked as one (:func:`content_problem`)."""
    suffix = Path(path).suffix.lower()
    if suffix not in RASTER_EXTENSIONS:
        raise UnresolvableConfigError(
            f"{field_label} uses {suffix or 'no'} extension; a population raster "
            f"must be a GeoTIFF ({', '.join(sorted(RASTER_EXTENSIONS))}).",
            context=source_error_context(field_label),
        )


# The first bytes of a TIFF: classic and BigTIFF, in both byte orders.
_TIFF_SIGNATURES = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

# The GDAL drivers each vector extension may turn out to be.
_JSON_DRIVERS = frozenset({"GeoJSON", "TopoJSON", "ESRIJSON", "JSONFG"})
_VECTOR_DRIVERS = {
    ".fgb": frozenset({"FlatGeobuf"}),
    ".gpkg": frozenset({"GPKG"}),
    ".geojson": _JSON_DRIVERS,
    ".json": _JSON_DRIVERS,
}

# A JSON made of empty lists takes about 30 times its size to parse, so one at a
# time. ponytail: a lock per process; a streaming parser if uploads ever queue.
_ONE_JSON = threading.Lock()

# The ``crs`` types a GeoJSON may state. A list of what is allowed, not of what
# GDAL fetches: it fetches any type that starts with ``link`` or ``url``.
_NAMED_CRS_TYPES = ("name", "epsg", "ogc")

_UNNAMED_TYPE = object()


def _as_gdal_compares(text: str) -> str:
    """Cut at the first NUL, without case."""
    return text.split("\0", 1)[0].lower()


def _check_object(pairs: list[tuple[str, Any]]) -> Any:
    """``json`` hook: refuse a ``crs`` object with a ``type`` that is not a named
    coordinate system. It sees every pair, so a repeated name hides nothing, and
    it keeps no object, so a large file is not held in memory as Python values."""
    unnamed = False
    for key, value in pairs:
        name = _as_gdal_compares(key)
        if name == "crs" and value is _UNNAMED_TYPE:
            raise ValueError("the crs is not a named coordinate system")
        if name == "type":
            named = isinstance(value, str) and (
                _as_gdal_compares(value) in _NAMED_CRS_TYPES
            )
            unnamed = unnamed or not named
    return _UNNAMED_TYPE if unnamed else None


def _no_number(_text: str) -> None:
    return None


def _bytes_are_safe(path: Path, suffix: str) -> bool:
    if suffix in RASTER_EXTENSIONS:
        with path.open("rb") as fp:
            if fp.read(4) not in _TIFF_SIGNATURES:
                return False
        import rasterio

        # GDAL opens the file this tag names, with any driver, once it wants an
        # overview; reading the tag opens nothing.
        with rasterio.open(path, driver="GTiff") as src:
            return not src.get_tag_item("OVERVIEW_FILE", "OVERVIEWS")
    if suffix == ".gpkg":
        with path.open("rb") as fp:
            return fp.read(16) == b"SQLite format 3\x00"
    if suffix == ".fgb":
        with path.open("rb") as fp:
            head = fp.read(8)  # "fgb", major version, "fgb", patch version
        return head[:3] == b"fgb" and head[4:7] == b"fgb"
    with _ONE_JSON:
        return _json_is_safe(path.read_bytes())


def _json_is_safe(data: bytes) -> bool:
    if not data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{"):
        return False
    json.loads(
        data,
        object_pairs_hook=_check_object,
        parse_float=_no_number,
        parse_int=_no_number,
        strict=False,  # GDAL accepts a tab or a line break inside a text
    )
    return True


def _opens_as_expected(path: Path, suffix: str) -> bool:
    """Whether GDAL reads the file as the format its extension names. The first
    bytes do not settle that: a JSON text can hold another format's opening, and
    GDAL asks each driver in turn. ``ghsci/__init__`` keeps the drivers that
    follow pointers from being asked."""
    import pyogrio

    if suffix == ".gpkg":
        # SQLite's own list: the type in ``sqlite_master`` can be a lie.
        tables = pyogrio.read_dataframe(
            path, sql="SELECT name, type FROM pragma_table_list", read_geometry=False
        )
        kinds = dict(zip(tables["name"], tables["type"], strict=True))
        for name, kind in kinds.items():
            # A view is a query the file brings along, and reading it can take
            # for ever.
            if kind == "view":
                return False
            # A virtual table's rows come from code, not from the file, and
            # some of that code reads other files. The one a GeoPackage needs
            # is its spatial index. That is recognised by what only SQLite can
            # give it: the index's own tables typed ``shadow``, which a table
            # merely named like one is not. Its declaration is not read: a
            # comment or a text in it can say anything.
            if kind == "virtual" and kinds.get(f"{name}_node") != "shadow":
                return False
    layers = pyogrio.list_layers(path)
    if not len(layers):
        return False
    driver = pyogrio.read_info(path, layer=str(layers[0][0]))["driver"]
    return driver in _VECTOR_DRIVERS[suffix]


def content_problem(path: Any) -> str | None:
    """Why GDAL must not open the vector or raster file at ``path``, or ``None``.

    GDAL picks its driver from the content, not from the name, and some formats
    name another file or an address, which GDAL then opens. So the content has to
    be what the extension says, and must not lead elsewhere. A file with any other
    extension is not checked: whoever hands a path to GDAL requires one of these
    first (:func:`ensure_single_file_vector_upload`, :func:`ensure_raster_upload`).
    """
    file = Path(path)
    suffix = file.suffix.lower()
    if suffix not in SINGLE_FILE_VECTOR_EXTENSIONS | RASTER_EXTENSIONS:
        return None
    try:
        safe = _bytes_are_safe(file, suffix) and (
            suffix in RASTER_EXTENSIONS or _opens_as_expected(file, suffix)
        )
    except (OSError, ValueError, RuntimeError):
        # Not JSON, not UTF-8, nested too deep, or not readable by GDAL: the errors
        # of rasterio and pyogrio are of these types.
        safe = False
    if safe:
        return None
    return (
        f"the file is not a valid {suffix} file, or it refers to another file or "
        "a web address"
    )


def user_uploads_root(uploads_dir: Any, owner_id: str | None) -> Path:
    """The per-user upload root under ``uploads_dir`` (21_MULTI_USER.md §6.1).

    Uploads used to land in ONE flat shared directory, with the absolute
    server path handed back to the client — so any user who learned a path
    could reference another user's file. Isolation is a per-user *root*, not
    a new mechanism: the existing sandbox validator already walks
    subdirectories component-by-component with ``O_NOFOLLOW``, so a path
    copied from another user simply fails ``relative_to`` and raises the
    already-hardened ``UnresolvableConfigError``.

    ``owner_id`` is ``None`` in ``disabled`` mode (and for pre-cutover data),
    which keeps the legacy flat root — the cutover migration is what moves
    those files under per-user roots.

    Deliberately lives here, beside the sandbox validator it parameterises,
    NOT in ``auth/``: uploads is the lower layer, and importing auth from it
    would invert the dependency (§9.1).
    """

    root = Path(uploads_dir)
    if owner_id is None:
        return root
    # `u/` namespaces per-user roots so they cannot collide with the legacy
    # flat files sitting beside them during and after the cutover.
    return root / "u" / owner_id


#: Draft-config keys whose values are filesystem paths. Kept explicit rather
#: than "anything that looks like a path": a heuristic that guesses wrong either
#: misses a file (breaking a project) or moves something unrelated. Shared by
#: the uploads cutover and the ownership transfer, which must agree about what
#: counts as a referenced upload or one of them strands a file the other moved.
CONFIG_PATH_FIELDS = ("path", "source_path", "gtfs_path", "feed_path")


def iter_config_paths(node: Any) -> list[tuple[Any, str, str]]:
    """Every ``(container, key, value)`` in a draft whose key names a path.

    Returns the containing dict so a caller can rewrite in place — which is
    what both the cutover and a transfer do after copying the file.
    """

    found: list[tuple[Any, str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in CONFIG_PATH_FIELDS and isinstance(value, str) and value:
                found.append((node, key, value))
            else:
                found.extend(iter_config_paths(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(iter_config_paths(item))
    return found


def rewrite_legacy_upload_paths(config: Any, aliases: Any) -> int:
    """Re-point a config's pre-cutover upload paths at their migrated copies.

    ``aliases`` maps a canonical pre-cutover path to where the uploads cutover
    copied it under its owner's root (21_MULTI_USER.md §6.1a). Mutates
    ``config`` in place; returns how many values changed.

    **Exact match only, never a prefix.** The whole point of the catalog is
    that "the path is under the old uploads root" is not authorization — it was
    true for every user's files. Only a path this owner's project is recorded
    as having referenced resolves, and a path with no entry is left alone so
    the sandbox refuses it exactly as it refuses any other outsider.

    Immutable snapshots are why this exists at all: the cutover rewrites the
    mutable draft, but a pinned snapshot is an audit record and its bytes are
    never edited — so the translation has to happen when the snapshot is read.
    """

    if not aliases:
        return 0
    changed = 0
    for container, key, raw in iter_config_paths(config):
        replacement = aliases.get(raw)
        if replacement is not None and replacement != raw:
            container[key] = replacement
            changed += 1
    return changed


def stage_source_file(
    source_path: Any,
    *,
    uploads_dir: Any,
    staging_dir: Any,
    max_size_bytes: int | None,
    field_label: str = "sources.population.params.source_path",
    extra_allowed_paths: Any = (),
) -> tuple[str, str]:
    """:func:`_stage_source_file`, its refusals named by the source behind
    ``field_label`` (:func:`source_error_context`)."""
    try:
        return _stage_source_file(
            source_path,
            uploads_dir=uploads_dir,
            staging_dir=staging_dir,
            max_size_bytes=max_size_bytes,
            field_label=field_label,
            extra_allowed_paths=extra_allowed_paths,
        )
    except UnresolvableConfigError as exc:
        for key, value in source_error_context(field_label).items():
            exc.context.setdefault(key, value)
        raise


def _stage_source_file(
    source_path: Any,
    *,
    uploads_dir: Any,
    staging_dir: Any,
    max_size_bytes: int | None,
    field_label: str,
    extra_allowed_paths: Any,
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
       ``staging_dir``.
    5. Check the copy's content (:func:`content_problem`): it is what
       GDAL will open. Return its path.

    Subsequent reads use the staged copy — an attacker mutating
    ``uploads_dir`` after this returns can't redirect them. The
    staged copy is left for the run's lifetime (cleanup is a
    follow-up alongside scratch_dir TTL).

    Returns ``(staged_path, content_sha256)``. The content hash is
    computed in-stream during the copy so the API handler can
    fold it into the apply identity (Codex M6 review #14: same
    path + different file bytes used to collide on the
    pre-staging config_hash).

    ``extra_allowed_paths``: EXACT resolved file paths trusted OUTSIDE
    ``uploads_dir`` — the app's own bundled example assets
    (``ghsci.bundled_data.example_asset_paths``), never a directory root
    (a root would trust every shipped file for any user-supplied path).
    An allowlisted candidate is staged/hashed through the identical
    NOFOLLOW + fstat + stream-copy pipeline, re-rooted at the file's own
    parent directory; a leaf symlink — even one placed AT the bundled
    path — is still refused by the O_NOFOLLOW open."""
    import hashlib
    import os
    import tempfile

    root = Path(uploads_dir).resolve(strict=False)
    candidate = Path(source_path)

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
            # Not under uploads_dir — exact-file allowlist fallback.
            # Parent-only resolve (leaf name kept as-typed, same rationale
            # as above): a symlink elsewhere pointing at a bundled file
            # resolves to the SYMLINK's own path, which is not in the
            # allowlist; a symlink placed at the bundled path itself is
            # caught by the O_NOFOLLOW leaf open below.
            parent_canonical = candidate.parent.resolve(strict=False)
            resolved = parent_canonical / candidate.name
            allowed = {
                Path(p).parent.resolve(strict=False) / Path(p).name
                for p in extra_allowed_paths
            }
            if resolved not in allowed:
                raise UnresolvableConfigError(
                    f"{field_label} resolves outside "
                    f"the configured uploads directory ({root!s})."
                ) from exc
            # Re-root the sandboxed walk at the allowlisted file's parent:
            # the single-leaf walk reuses the exact NOFOLLOW/fstat/copy
            # pipeline below, unchanged.
            root = parent_canonical
            relative = Path(resolved.name)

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
        # NOFOLLOW the root too — it is the last link in the walk that would
        # otherwise be unguarded. ``root`` is already ``resolve()``-canonicalised,
        # so a legitimately symlinked ``uploads_dir`` is unaffected; NOFOLLOW only
        # rejects a post-resolve swap of the root to a symlink (the TOCTOU the
        # per-component NOFOLLOW closes for every child). O_DIRECTORY already
        # enforces that the root is a directory.
        cur_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | nofollow)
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
            else:
                # O_NONBLOCK on the leaf, or a FIFO under uploads_dir hangs the
                # apply forever. The regular-file check below is what refuses a
                # FIFO, and it cannot run until the open returns — but a
                # read-only open on a FIFO blocks until somebody opens the write
                # end, which nobody ever does. Verified: it hangs.
                #
                # No effect on a regular file, which is the only thing that gets
                # past the fstat: regular files are always ready, so reads
                # behave identically with the flag set.
                flags |= getattr(os, "O_NONBLOCK", 0)
            try:
                next_fd = os.open(part, flags, dir_fd=cur_fd)
            except FileNotFoundError as exc:
                raise UnresolvableConfigError(
                    f"{field_label} {source_path!r} does not exist"
                ) from exc
            except OSError as exc:
                if exc.errno == errno.ELOOP:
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

        staging_root = Path(staging_dir)
        staging_root.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        # Track the staged path so we can unlink it on read errors —
        # Codex M6 review #23 caught a leak path where a copy/read
        # exception after NamedTemporaryFile(delete=False) left the
        # empty/partial staged file behind.
        staged_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=staging_root,
                prefix="staged_",
                suffix=candidate.suffix or "",
                delete=False,
            ) as out:
                staged_path = Path(out.name)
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

    if problem := content_problem(staged_path):
        staged_path.unlink(missing_ok=True)
        raise UnresolvableConfigError(f"{field_label}: {problem}.")

    return str(staged_path), digest.hexdigest()


__all__ = [
    "CONFIG_PATH_FIELDS",
    "RASTER_EXTENSIONS",
    "SINGLE_FILE_VECTOR_EXTENSIONS",
    "content_problem",
    "ensure_raster_upload",
    "ensure_single_file_vector_upload",
    "iter_config_paths",
    "rewrite_legacy_upload_paths",
    "source_error_context",
    "stage_source_file",
    "user_uploads_root",
]
