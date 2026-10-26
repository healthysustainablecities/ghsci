"""Which code and libraries a cached result depends on.

A cached result must be recomputed when the code that produced it changes.
Hashing the repository's commit over-invalidates: any edit anywhere recomputes
everything. Hashing one package under-invalidates: a helper it imports from
elsewhere can change results without changing the key. These helpers find what
a package actually imports, transitively, and the library versions results can
move with.

:func:`software_versions` is the readable record of the same versions plus the
software the code identity does not hash, stored beside results rather than in
any key.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import importlib.util
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Iterator
from importlib import metadata
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent

# The numeric, geometry and I/O libraries derived values are computed with. An
# upgrade can move results in the last bits, so it must not reuse them.
_LIBRARIES = (
    "numpy",
    "scipy",
    "numba",
    "pandas",
    "geopandas",
    "pyarrow",
    "shapely",
    "pyproj",
    "rasterio",
    "exactextract",
    "pyogrio",
    "osmium",
    "osmnx",
    "quackosm",
    "rustworkx",
    "networkx",
    "duckdb",
)


# Inputs are read, and a loader's rows are written, through one of these, chosen
# at run time, which static imports cannot see.
_STORAGE_ADAPTERS = ("ghsci.storage.duckdb", "ghsci_server.storage_postgres")


def import_closure(
    roots: Iterable[Path], within: Callable[[Path], bool] = lambda _: True
) -> set[Path]:
    """The ``roots`` plus every ``ghsci`` source file they import, transitively,
    following only files ``within`` accepts. Function-level imports count."""
    seen: set[Path] = set()
    todo = [p.resolve() for p in roots]
    while todo:
        path = todo.pop()
        if path not in seen:
            seen.add(path)
            todo.extend(p for p in _imported_ghsci_files(path) if within(p))
    return seen


def _imported_ghsci_files(path: Path) -> Iterator[Path]:
    # A module's package is its parent; an ``__init__``'s package is itself,
    # which is also its parent path. Either way relative imports resolve here.
    package = path.relative_to(_SRC).with_suffix("").parts[:-1]
    for node in ast.walk(ast.parse(path.read_bytes())):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package[: len(package) - node.level + 1]
                base = ".".join([*parent, *([base] if base else [])])
            names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
        else:
            continue
        for name in names:
            if name.split(".")[0] not in ("ghsci", "ghsci_server"):
                continue
            candidate = _SRC.joinpath(*name.split("."))
            for found in (candidate / "__init__.py", candidate.with_suffix(".py")):
                if found.is_file():
                    yield found.resolve()


def storage_code_files() -> set[Path]:
    """Both storage adapters plus the shared storage modules they import,
    transitively. A read query that changes changes inputs without changing
    their identities, and a write path that changes changes what is stored.
    The walk stays inside the storage packages: the settings, catalog and
    publishing modules the adapters also import are not storage code, and
    neither is the control plane they reach through them."""
    roots: list[Path] = []
    for package in _STORAGE_ADAPTERS:
        spec = importlib.util.find_spec(package)
        if spec is not None and spec.origin is not None:
            roots += Path(spec.origin).resolve().parent.rglob("*.py")
    return import_closure(
        roots,
        within=lambda p: (
            p.relative_to(_SRC).parts[:2]
            in {("ghsci", "storage"), ("ghsci_server", "storage_postgres")}
        ),
    )


def files_digest(files: Iterable[Path]) -> str:
    """SHA-256 over the files' paths (relative to the source root) and bytes."""
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(_SRC).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


@functools.cache
def library_versions() -> str:
    """The installed versions of ``_LIBRARIES`` plus the GEOS and PROJ runtimes."""
    import pyproj
    import shapely

    versions = []
    for dist in _LIBRARIES:
        try:
            versions.append(f"{dist}={metadata.version(dist)}")
        except metadata.PackageNotFoundError:
            versions.append(f"{dist}=absent")
    versions.append(f"geos={shapely.geos_version_string}")
    versions.append(f"proj={pyproj.proj_version_str}")
    return ";".join(versions)


#: A version that is there but cannot be read, and a tool that is not there.
UNKNOWN = "unknown"
ABSENT = "absent"


def software_versions(*, tippecanoe_path: str = "tippecanoe") -> dict[str, str]:
    """What a result was computed with, by name, for the record.

    Every entry of :func:`library_versions` as it is hashed, then what the code
    identity leaves out: the EPSG registry in pyproj's PROJ database, typst (the
    reports), tippecanoe at ``tippecanoe_path`` (the map tiles) and DuckDB's
    spatial extension with the PROJ, GDAL, GEOS and EPSG built into it. Never
    hashed into a cache key, so recording another tool here recomputes nothing.
    A version that cannot be read is ``"unknown"``, never guessed. Read once per
    process, as ``code_version`` is."""
    return dict(_software_versions(tippecanoe_path))


@functools.cache
def _software_versions(tippecanoe_path: str) -> tuple[tuple[str, str], ...]:
    from pyproj.database import get_database_metadata

    # Deferred, so the code-identity helpers above import nothing of storage.
    from ghsci.storage.duckdb.spatial_session import spatial_extension_versions

    versions = dict(entry.split("=", 1) for entry in library_versions().split(";"))
    versions["epsg"] = get_database_metadata("EPSG.VERSION") or UNKNOWN
    try:
        versions["typst"] = metadata.version("typst")
    except metadata.PackageNotFoundError:
        versions["typst"] = ABSENT
    versions["tippecanoe"] = tippecanoe_version(tippecanoe_path)
    versions.update(spatial_extension_versions())
    return tuple(versions.items())


def tippecanoe_version(tippecanoe_path: str) -> str:
    """The version tippecanoe at ``tippecanoe_path`` prints (``tippecanoe
    v2.79.0`` on stderr), ``"absent"`` when there is none."""
    executable = shutil.which(tippecanoe_path)
    if executable is None:
        return ABSENT
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, resolved path
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    banner = f"{completed.stderr} {completed.stdout}"
    match = re.search(r"v?(\d+\.\d+(?:\.\d+)?)", banner)
    return match.group(1) if match else UNKNOWN
