"""Discovery for the optional third-party tier.

Two things have to be true before r5py can be used, and neither is true of a
plain install:

* **A COMPATIBLE JDK.** Not merely "java is installed". R5 ships a jar that a
  too-old JVM cannot read and a too-new one refuses — on the machine this was
  written, ``java`` on ``PATH`` is 25 and r5py fails on it, while a 22 sitting
  beside it works. A version check would therefore have to encode R5's
  supported window and keep it current; importing r5py in a throwaway
  subprocess asks the question directly instead, and stays true when that
  window moves.
* **REAL OSM DATA.** R5 declines to snap onto a hand-built toy grid, so the
  cross-check needs an actual extract. Any local ``.osm.pbf`` will do; the
  harness clips a small AOI out of it.

Both are dev-machine conditions. When either is missing the tier SKIPS with
the reason, and the tiers that need neither still run — the community install
never needs Java.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]

#: The AOI both engines are compared on: a ~1.3 km box over central Florence.
#: Big enough for real routing (turns, one-ways, dead ends), small enough that
#: both engines build in seconds.
AOI = (11.248, 43.768, 11.266, 43.780)

#: Point this at an ``.osm.pbf`` to choose the extract the cross-check clips.
PBF_ENV = "GHSCI_VALIDATION_PBF"
#: Point this at a JDK home to skip discovery (e.g. in CI).
JAVA_HOME_ENV = "GHSCI_VALIDATION_JAVA_HOME"

_R5PY_PROBE = "import warnings; warnings.filterwarnings('ignore'); import r5py"


def _candidate_java_homes() -> list[str]:
    """JDK homes worth trying, best guess first.

    An explicit override wins. Otherwise every JDK ``java_home`` knows about
    (macOS), plus whatever ``JAVA_HOME`` already says, plus the common Linux
    location — newest first, since R5 tracks forward and the old JDK on a
    machine is usually the stale one.
    """
    override = os.environ.get(JAVA_HOME_ENV)
    if override:
        return [override]

    candidates: list[str] = []
    java_home_tool = Path("/usr/libexec/java_home")
    if java_home_tool.is_file():
        probe = subprocess.run(
            [str(java_home_tool), "-V"], capture_output=True, text=True
        )
        # `java_home -V` writes its inventory to stderr, one JDK per line,
        # each ending in the home path.
        for line in probe.stderr.splitlines():
            # The path is the tail of the line and MAY CONTAIN SPACES
            # ("/Library/Java Home/..."), so anchor on the last field that
            # starts a path rather than splitting on whitespace.
            found = re.search(r"\s(/\S.*)$", line)
            path = found.group(1).strip() if found else ""
            if path and Path(path, "bin", "java").is_file():
                candidates.append(path)
    existing = os.environ.get("JAVA_HOME")
    if existing:
        candidates.append(existing)
    candidates.extend(
        str(p)
        for p in sorted(Path("/usr/lib/jvm").glob("*"), reverse=True)
        if (p / "bin" / "java").is_file()
    )
    seen: set[str] = set()
    return [c for c in candidates if not (c in seen or seen.add(c))]


@functools.cache
def working_java_home() -> str | None:
    """A JDK that can actually load R5, or ``None``.

    Each candidate is tried by importing r5py in a subprocess, because a failed
    JVM start cannot be undone inside this process: jpype starts the JVM once,
    and a bad first choice would poison the session.
    """
    for candidate in _candidate_java_homes():
        probe = subprocess.run(
            [sys.executable, "-c", _R5PY_PROBE],
            env={**os.environ, "JAVA_HOME": candidate},
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            return candidate
    return None


@functools.cache
def source_pbfs() -> tuple[Path, ...]:
    """Local OSM extracts to clip the cross-check AOI from, best first.

    Smallest first: the clip reads the whole file, and every candidate covers
    far more ground than the AOI needs. All of them are returned rather than
    just the best guess, because a cache can hold a truncated download that
    only reveals itself part-way through the read — the caller tries the next
    one instead of failing the tier.
    """
    override = os.environ.get(PBF_ENV)
    if override:
        path = Path(override)
        return (path,) if path.is_file() else ()
    return tuple(
        sorted(
            (
                p
                for p in (_REPO / "data" / "cache" / "osm").rglob("*.osm.pbf")
                # Staging files are partial downloads by definition.
                if ".staging" not in str(p)
            ),
            key=lambda p: p.stat().st_size,
        )
    )


@pytest.fixture(scope="session")
def r5py_environment() -> str:
    """JAVA_HOME for a working r5py, or skip the tier with the reason."""
    if shutil.which("java") is None:
        pytest.skip("no java on PATH: the third-party tier is optional")
    home = working_java_home()
    if home is None:
        pytest.skip(
            "no installed JDK could load R5 (r5py missing, or every JDK is "
            "outside the window R5 supports) — install the `validation` extra "
            f"and/or set {JAVA_HOME_ENV}"
        )
    os.environ["JAVA_HOME"] = home
    return home


@pytest.fixture(scope="session")
def validation_pbf() -> tuple[Path, ...]:
    """Local OSM extracts, or skip: R5 will not snap onto a synthetic grid."""
    paths = source_pbfs()
    if not paths:
        pytest.skip(
            "no local .osm.pbf to cross-check against — set "
            f"{PBF_ENV} to one (any region; a small AOI is clipped out of it)"
        )
    return paths


def _clip(source: Path, destination: Path) -> None:
    """Write the AOI's highway network out of ``source`` as its own PBF."""
    import osmium

    class _Clip(osmium.SimpleHandler):
        def __init__(self, writer: object) -> None:
            super().__init__()
            self._writer = writer
            self._inside: set[int] = set()

        def node(self, node: object) -> None:
            location = node.location
            if AOI[0] <= location.lon <= AOI[2] and AOI[1] <= location.lat <= AOI[3]:
                self._inside.add(node.id)
                self._writer.add_node(node)

        def way(self, way: object) -> None:
            if "highway" not in way.tags:
                return
            refs = [n.ref for n in way.nodes]
            # Whole ways only: a way with a dangling ref is a way whose
            # geometry neither engine can build, and keeping it would make the
            # two disagree for a reason that has nothing to do with routing.
            if refs and all(ref in self._inside for ref in refs):
                self._writer.add_way(way)

    with osmium.SimpleWriter(str(destination)) as writer:
        _Clip(writer).apply_file(str(source), locations=True)


@pytest.fixture(scope="session")
def clipped_pbf(
    validation_pbf: tuple[Path, ...], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """The AOI clipped out of the first extract that can supply it.

    Session-scoped, so both the third-party tier and the directed tier share
    one clip of what may be a several-hundred-megabyte read.
    """
    root = tmp_path_factory.mktemp("validation-aoi")
    tried: list[str] = []
    for index, source in enumerate(validation_pbf):
        destination = root / f"aoi-{index}.osm.pbf"
        try:
            _clip(source, destination)
        except RuntimeError as error:  # truncated download, unreadable PBF
            tried.append(f"{source.name}: {error}")
            continue
        if destination.stat().st_size >= 10_000:
            return destination
        tried.append(f"{source.name}: AOI {AOI} is empty in it")
    pytest.skip(
        "no local extract could supply the cross-check AOI — set "
        f"{PBF_ENV} to one that covers it. Tried: {'; '.join(tried) or 'none'}"
    )
