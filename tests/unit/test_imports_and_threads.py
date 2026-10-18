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
time the pool starts, so no first import ever happens on a thread. Each case runs
in a fresh interpreter, because pytest's own process has imported everything.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[2] / "src")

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
