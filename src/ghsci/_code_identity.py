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
from collections.abc import Iterable, Iterator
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


def import_closure(roots: Iterable[Path]) -> set[Path]:
    """The ``roots`` plus every ``ghsci`` source file they import, transitively.
    Function-level imports count."""
    seen: set[Path] = set()
    todo = [p.resolve() for p in roots]
    while todo:
        path = todo.pop()
        if path not in seen:
            seen.add(path)
            todo.extend(_imported_ghsci_files(path))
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
