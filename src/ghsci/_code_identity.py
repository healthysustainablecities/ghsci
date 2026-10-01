"""Which code and libraries a cached result depends on.

A cached result must be recomputed when the code that produced it changes.
Hashing the repository's commit over-invalidates: any edit anywhere recomputes
everything. Hashing one package under-invalidates: a helper it imports from
elsewhere can change results without changing the key. These helpers find what
a package actually imports, transitively, and the library versions results can
move with.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import importlib.util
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
