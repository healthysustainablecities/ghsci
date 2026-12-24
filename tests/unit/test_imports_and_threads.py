"""Tier 2 — a process finishes its imports before it starts threads.

Python takes one lock per module while it imports it. Two threads making first
imports that take two locks in opposite orders deadlock, and CPython raises
``_DeadlockError`` in one of them. That stopped a data preparation run's GTFS
source with ``deadlock detected by _ModuleLock('ghsci.cache.sources')``: the
worker's download threads (OSM, GTFS, population) each made the process's first
import of ``ghsci.cache``, one through the package (whose ``__init__`` imports
``ghsci.cache.sources``) and one through ``ghsci.cache.sources`` itself (which
needs the package first).

The rule these tests hold: what a pool thread imports is already imported by the
time the pool starts, so no first import ever happens on a thread. Startup loads
the first-party packages; ``ghsci.orchestration.preload`` imports the rest before
the orchestrator starts a pool. Runtime cases run in a fresh interpreter, because
pytest's own process has imported everything.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from ghsci.orchestration.preload import PRELOAD

_SRC = str(Path(__file__).resolve().parents[2] / "src")
_FIRST_PARTY = ("ghsci", "ghsci_server")

# What ``python -m ghsci.orchestration.worker`` loads before ``main()`` starts a
# thread, and what the API process loads before it serves.
_WORKER = "ghsci.orchestration.worker"
_API = "ghsci.api.app"


def _python(code: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-c",
            f"import sys; sys.path.insert(0, {_SRC!r})\n{code}",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _output(process: subprocess.Popen[str]) -> str:
    out, _ = process.communicate(timeout=120)
    assert process.returncode == 0, out
    return out.strip()


def test_startup_loads_the_cache_before_any_thread() -> None:
    """The cache and the storage it opens are loaded at startup, in the worker and
    in the API, whether or not the deployment enables the cache."""
    wanted = [
        "ghsci.cache",
        "ghsci.cache.artifacts",
        "ghsci.cache.sources",
        "ghsci.storage.sqlite.repositories",
    ]
    for entry in (_WORKER, _API):
        missing = _output(
            _python(
                f"import {entry}\nprint([m for m in {wanted!r} if m not in sys.modules])"
            )
        )
        assert missing == "[]", f"after `import {entry}`, not yet loaded: {missing}"


_RACE = f"""
import threading, time
import {_WORKER}


# Slows the search for ``ghsci.cache``: the step a thread takes while it holds the
# package's lock but before the package is in ``sys.modules``, the window in which
# the download threads met.
class ColdDisk:
    def find_spec(self, name, path, target=None):
        if name == "ghsci.cache":
            time.sleep(0.3)
        return None


sys.meta_path.insert(0, ColdDisk())
errors = []


def first_import(statement, after):
    time.sleep(after)
    try:
        exec(statement, {{}})
    except Exception as exc:
        errors.append(f"{{type(exc).__name__}}: {{exc}}")


threads = [
    # the package first (loaders/_artifact_cache.py), then its submodule (osm.py)
    threading.Thread(target=first_import, args=("from ghsci.cache import artifact_cache_for", 0)),
    threading.Thread(
        target=first_import, args=("from ghsci.cache.sources import source_catalog_for", 0.1)
    ),
]
for t in threads:
    t.start()
for t in threads:
    t.join()
print(errors)
"""


def test_the_download_threads_cache_imports_never_deadlock() -> None:
    """The download threads' cache imports after the worker's startup imports, the
    package's search slowed as on a cold disk. Before the fix this raised
    ``_DeadlockError: deadlock detected by _ModuleLock('ghsci.cache.sources')``."""
    assert _output(_python(_RACE)) == "[]"


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(_SRC).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _target(node: ast.ImportFrom, module: str, is_package: bool) -> str:
    """The absolute module an ``import from`` names (relative ones resolved)."""
    if node.level == 0:
        return node.module or ""
    base = module.split(".") if is_package else module.split(".")[:-1]
    base = base[: len(base) - (node.level - 1)]
    return ".".join([*base, node.module] if node.module else base)


def _imports_inside_functions(*directories: str) -> Iterator[tuple[str, str]]:
    """``(module, "file:line")`` for every import made inside a function under the
    given ``src/ghsci`` directories, ``if TYPE_CHECKING`` blocks left out. ``from
    a import b`` yields ``a``, and ``a.b`` too when ``b`` is a submodule."""
    for directory in directories:
        for path in sorted(Path(_SRC, "ghsci", directory).rglob("*.py")):
            module, is_package = _module_name(path), path.name == "__init__.py"
            tree = ast.parse(path.read_text())
            checking = {
                id(n)
                for node in ast.walk(tree)
                if isinstance(node, ast.If)
                and "TYPE_CHECKING" in ast.unparse(node.test)
                for n in ast.walk(node)
            }
            for function in ast.walk(tree):
                if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                for node in ast.walk(function):
                    where = f"{path.relative_to(_SRC)}:{getattr(node, 'lineno', 0)}"
                    if id(node) in checking:
                        continue
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            yield alias.name, where
                    elif isinstance(node, ast.ImportFrom):
                        target = _target(node, module, is_package)
                        yield target, where
                        if target.startswith(_FIRST_PARTY):
                            continue
                        for alias in node.names:
                            name = f"{target}.{alias.name}"
                            try:
                                if importlib.util.find_spec(name) is not None:
                                    yield name, where
                            except (ImportError, ValueError):
                                pass


def test_every_third_party_module_a_phase_imports_on_threads_is_preloaded() -> None:
    """Each phase's preload is exactly the third-party modules its code imports
    inside functions: a new one is listed before it can be a thread's first
    import, and one no longer used leaves the list."""
    phases = {
        "data_preparation": ("loaders", "spatial", "roi"),
        "indicators": ("indicators", "spatial", "roi"),
    }
    for phase, directories in phases.items():
        found: dict[str, str] = {}
        for module, where in _imports_inside_functions(*directories):
            top = module.partition(".")[0]
            if top not in _FIRST_PARTY and top not in sys.stdlib_module_names:
                found.setdefault(module, where)
        listed = {m for m in PRELOAD[phase] if not m.startswith(_FIRST_PARTY)}
        missing = {m: found[m] for m in sorted(found.keys() - listed)}
        assert not missing, f"add to PRELOAD[{phase!r}]: {missing}"
        assert not listed - found.keys(), (
            f"no longer imported: {sorted(listed - found.keys())}"
        )


def test_packages_the_threads_import_lazily_are_loaded_before_the_pools() -> None:
    """A first-party package whose ``__init__`` imports its own submodules
    inverts the lock order when one thread imports it and another a submodule,
    as ``ghsci.cache`` did. Each one the threads' code imports inside a function
    is loaded by the worker's startup and the preloads, before any pool starts."""
    facades = set()
    for init in Path(_SRC).rglob("__init__.py"):
        package = _module_name(init)
        for node in ast.parse(init.read_text()).body:
            if isinstance(node, ast.ImportFrom):
                target = _target(node, package, True)
                named = [target, *(f"{target}.{a.name}" for a in node.names)]
            elif isinstance(node, ast.Import):
                named = [a.name for a in node.names]
            else:
                continue
            if any(n.startswith(f"{package}.") for n in named):
                facades.add(package)
    threads = (
        "loaders",
        "indicators",
        "spatial",
        "roi",
        "cache",
        "orchestration",
        "storage",
    )
    lazy: dict[str, str] = {}
    for module, where in _imports_inside_functions(*threads):
        for package in facades:
            if module == package or module.startswith(f"{package}."):
                lazy.setdefault(package, where)
    loaded = _output(
        _python(
            f"import {_WORKER}\n"
            "from ghsci.orchestration.preload import preload\n"
            "preload('data_preparation'); preload('indicators')\n"
            f"print(sorted(p for p in {sorted(lazy)!r} if p not in sys.modules))"
        )
    )
    assert loaded == "[]", (
        f"imported inside functions on threads, not loaded first: {loaded} {lazy}"
    )


def test_a_first_import_on_a_thread_is_reported() -> None:
    """The worker's detector for what no scan of this code sees (a library's own
    deferred imports): a package first imported on a thread is logged by name;
    one on the main thread is not, nor a submodule of a package already loaded,
    nor one preload found not installed."""
    out = _output(
        _python(
            "import logging, threading\n"
            "logging.basicConfig(stream=sys.stdout, format='%(message)s')\n"
            "from ghsci.orchestration import preload\n"
            "preload.warn_on_thread_imports()\n"
            "preload._absent.add('no_such_module')  # as preload records one not installed\n"
            "import colorsys\n"
            "import json\n"
            "def run():\n"
            "    import tabnanny\n"
            "    import json.tool  # a library's own submodule, its package loaded\n"
            "    try:\n"
            "        import no_such_module\n"
            "    except ImportError:\n"
            "        pass\n"
            "t = threading.Thread(target=run, name='download_0')\n"
            "t.start(); t.join()\n"
        )
    )
    assert "module first imported on thread download_0: tabnanny" in out
    assert "colorsys" not in out
    assert "json" not in out
    assert "no_such_module" not in out


def test_the_worker_entry_point_is_a_package_main() -> None:
    """``multiprocessing``'s ``spawn`` re-imports the parent's main module in
    every child unless its name ends in ``.__main__``; QuackOSM spawns several
    children per conversion, and each re-imported the whole worker."""
    import importlib.util
    from pathlib import Path

    import ghsci.orchestration.worker as worker

    assert importlib.util.find_spec("ghsci.orchestration.worker.__main__") is not None
    assert 'if __name__ == "__main__"' not in Path(worker.__file__).read_text()
