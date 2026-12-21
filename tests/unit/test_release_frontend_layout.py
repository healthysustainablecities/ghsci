"""The release builds the frontend in a copy, ``$R/web``, beside ``$R/source``.

The repo builds it as ``svelte/`` beside ``src/``. A file the build reads by a
path outside ``svelte/`` therefore exists in CI and is missing on the box: #627's
``../src/ghsci/i18n/languages.json`` failed every release with ENOENT while CI
stayed green. So every repo directory ``vite.config.ts`` reaches through ``../``
must be linked by ``release.sh`` from ``$R/<dir>`` into ``source/<dir>`` for the
build, and the link removed once the build is done.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_VITE_CONFIG = _ROOT / "svelte" / "vite.config.ts"
_RELEASE_SH = _ROOT / "deploy" / "release.sh"


def _dirs_read_outside_svelte() -> set[str]:
    """The top-level repo directories named by a ``'../<dir>/…'`` literal."""
    return set(re.findall(r"""['"]\.\./([^/'"]+)/""", _VITE_CONFIG.read_text()))


def test_the_guard_sees_the_reads_it_exists_for() -> None:
    # The shared UI language list. If this read moves, keep the guard seeing it.
    assert "src" in _dirs_read_outside_svelte()


def test_every_directory_the_build_reads_is_linked_for_the_build() -> None:
    script = _RELEASE_SH.read_text()
    build = script.index("npm run build")
    for directory in _dirs_read_outside_svelte():
        link = f'ln -s source/{directory} "$R/{directory}"'
        unlink = f'rm "$R/{directory}"'
        assert link in script, (
            f"release.sh must link {directory}/ for the frontend build"
        )
        assert unlink in script, (
            f"release.sh must remove the {directory}/ link after it"
        )
        assert script.index(link) < build < script.index(unlink), directory


def test_node_keeps_no_compile_cache_in_the_shared_tmp() -> None:
    script = _RELEASE_SH.read_text()
    off = script.index("\nexport NODE_DISABLE_COMPILE_CACHE=1\n")
    assert off < script.index("npm --version") < script.index("npm ci --no-audit")
