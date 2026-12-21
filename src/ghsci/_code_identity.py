"""Which code and libraries a cached result depends on.

A cached result must be recomputed when the code that produced it changes.
Hashing the repository's commit over-invalidates: any edit anywhere recomputes
everything. Hashing one package under-invalidates: a helper it imports from
elsewhere can change results without changing the key. These helpers find what
a package actually imports, transitively, and the library versions results can
move with.

What is hashed of a module is what it computes: its syntax tree without its
docstrings (:func:`canonical_source`), not its bytes. A file's bytes also move
with a reworded docstring, a comment or a reflowed line, and each such edit to
any hashed module used to recompute every project.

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
import threading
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
    "gtfs-kit",
)


# Inputs are read, and a loader's rows are written, through one of these, chosen
# at run time, which static imports cannot see.
_STORAGE_ADAPTERS = ("ghsci.storage.duckdb", "ghsci_server.storage_postgres")


def cache_once[**P, T](fn: Callable[P, T]) -> functools._lru_cache_wrapper[T]:
    """:func:`functools.cache` whose concurrent callers wait for one computation.

    ``functools.cache`` alone lets every thread that misses compute: after a
    restart, three requests hashing the same code at once each took three times
    as long as one."""
    lock = threading.RLock()
    cached = functools.cache(fn)

    @functools.wraps(fn)
    def once(*args: P.args, **kwargs: P.kwargs) -> T:
        with lock:
            return cached(*args, **kwargs)  # type: ignore[arg-type]

    once.cache_clear = cached.cache_clear  # type: ignore[attr-defined]
    once.cache_info = cached.cache_info  # type: ignore[attr-defined]
    return once  # type: ignore[return-value]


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
    for base, names in _imports(path.read_bytes(), package):
        # ``from pkg import submodule`` reads the submodule, not what the
        # package's ``__init__`` imports: ``from ghsci.loaders.builtins
        # import _upstreams`` would otherwise reach every loader the
        # builtins package registers, so an edit to one loader would move
        # every other loader's identity. The package counts when a name is
        # one it defines rather than a submodule.
        if base is not None and not all(_module_file(name) for name in names):
            names = (base, *names)
        for name in names:
            found = _module_file(name)
            if found is not None:
                yield found


@functools.lru_cache(maxsize=1024)
def _imports(
    source: bytes, package: tuple[str, ...]
) -> tuple[tuple[str | None, tuple[str, ...]], ...]:
    """Each import of a module in ``package``: the module a ``from`` import names
    (``None`` for a plain ``import``) and the dotted names it brings in.

    Keyed by the module's text, so an edited file is read afresh. Every loader's
    walk passes through mostly the same files, and parsing them again for each
    was most of the time it took."""
    found: list[tuple[str | None, tuple[str, ...]]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.append((None, tuple(alias.name for alias in node.names)))
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package[: len(package) - node.level + 1]
                base = ".".join([*parent, *([base] if base else [])])
            found.append((base, tuple(f"{base}.{alias.name}" for alias in node.names)))
    return tuple(found)


def _module_file(name: str) -> Path | None:
    """The ``ghsci`` source file a dotted module name resolves to, if any."""
    if name.split(".")[0] not in ("ghsci", "ghsci_server"):
        return None
    candidate = _SRC.joinpath(*name.split("."))
    for found in (candidate / "__init__.py", candidate.with_suffix(".py")):
        if found.is_file():
            return found.resolve()
    return None


@cache_once
def storage_code_files() -> frozenset[Path]:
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
    return frozenset(
        import_closure(
            roots,
            within=lambda p: (
                p.relative_to(_SRC).parts[:2]
                in {("ghsci", "storage"), ("ghsci_server", "storage_postgres")}
            ),
        )
    )


def files_digest(files: Iterable[Path]) -> str:
    """SHA-256 over the files' paths (relative to the source root) and their
    :func:`source_digest`, so editing a docstring or a comment moves nothing."""
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(_SRC).as_posix().encode())
        digest.update(b"\0")
        digest.update(source_digest(path.read_bytes()).encode())
        digest.update(b"\0")
    return digest.hexdigest()


def code_identity(files: Iterable[Path]) -> str:
    """The code a result depends on: :func:`files_digest` of ``files`` plus the
    :func:`library_versions` it is computed with. The one composition every
    loader's and every indicator's code identity is built from."""
    digest = hashlib.sha256()
    digest.update(files_digest(files).encode())
    digest.update(library_versions().encode())
    return digest.hexdigest()


@functools.lru_cache(maxsize=1024)
def source_digest(source: bytes) -> str:
    """SHA-256 of one module's :func:`canonical_source`. Source that does not
    parse hashes its bytes instead, under a ``bytes:`` prefix, so it can never
    share a digest with source that does."""
    try:
        canonical = canonical_source(source)
    except (SyntaxError, ValueError):
        return "bytes:" + hashlib.sha256(source).hexdigest()
    return hashlib.sha256(canonical.encode()).hexdigest()


# The bodies whose first statement, when it is a string, is a docstring.
_DOCUMENTED = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def canonical_source(source: str | bytes) -> str:
    """A module as the code identity hashes it: its syntax tree, without its
    docstrings.

    Comments, blank lines, line breaks and positions are not in the tree, and a
    docstring is the first statement of a module, class or function body when
    that statement is a string. Nothing GHSCI computes reads one (a later string
    in a class body is a pydantic field description, and stays).

    The text is defined here, not borrowed from ``ast.dump``, whose output
    differs between Python versions. A node is written as its class name and
    its fields sorted by name, leaving out a field that is ``None`` or an empty
    list, so a field a Python release adds to old syntax as ``None`` or ``[]``
    changes nothing. A constant is written as its type and ``repr``. The form
    is pinned by ``tests/unit/test_semantic_code_identity.py``: changing it
    recomputes every project once."""
    tree = ast.parse(source)
    for node in [n for n in ast.walk(tree) if isinstance(n, _DOCUMENTED)]:
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            del body[0]
    return _write_tree(tree)


def _write_tree(tree: ast.AST) -> str:
    # Iterative: a long chain of binary operators nests as deep as it is long,
    # and the recursion limit is no reason for a cache key to fail.
    out: list[str] = []
    todo: list[tuple[bool, object]] = [(False, tree)]
    while todo:
        is_text, item = todo.pop()
        if is_text:
            out.append(item)  # type: ignore[arg-type]
        elif isinstance(item, ast.AST):
            parts: list[tuple[bool, object]] = [(True, f"{type(item).__name__}(")]
            separator = ""
            for name in sorted(item._fields):
                value = getattr(item, name, None)
                # ``Constant(value=None)`` is the literal ``None``, not an
                # absent field.
                absent = value is None and not (
                    name == "value" and isinstance(item, ast.Constant)
                )
                if absent or (isinstance(value, list) and not value):
                    continue
                parts += [(True, f"{separator}{name}="), (False, value)]
                separator = ","
            parts.append((True, ")"))
            todo.extend(reversed(parts))
        elif isinstance(item, list):
            parts = [(True, "[")]
            for index, element in enumerate(item):
                if index:
                    parts.append((True, ","))
                parts.append((False, element))
            parts.append((True, "]"))
            todo.extend(reversed(parts))
        else:
            out.append(f"{type(item).__name__}:{item!r}")
    return "".join(out)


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
