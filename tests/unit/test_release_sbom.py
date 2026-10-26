"""Every release carries its bills of materials (deploy/sbom.sh, plan SEC-3).

Run for real against a release directory holding this repository's own locks: an
SBOM that names other packages than the hash-checked install, or a frontend one
that lists build tools as if they shipped, is worse than none.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "deploy" / "sbom.sh"


def test_release_sh_writes_the_sbom_before_the_release_is_sealed() -> None:
    release = (_ROOT / "deploy" / "release.sh").read_text()
    call = 'bash "$R/source/deploy/sbom.sh" "$R" "$V/uv" || die'
    assert call in release
    assert release.index(call) < release.index('chmod -R a-w "$R"')


@pytest.fixture
def release(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    (source / "svelte").mkdir(parents=True)
    for name in ("pyproject.toml", "uv.lock", "README.md"):
        shutil.copy(_ROOT / name, source / name)
    for name in ("package.json", "package-lock.json"):
        shutil.copy(_ROOT / "svelte" / name, source / "svelte" / name)
    return tmp_path


@pytest.mark.skipif(shutil.which("npm") is None, reason="npm is not on PATH")
def test_the_sbom_names_what_the_release_installs_and_bundles(release: Path) -> None:
    uv = [sys.executable, "-m", "uv"]
    wrapper = release / "uv"
    wrapper.write_text(f'#!/bin/sh\nexec {" ".join(uv)} "$@"\n')
    wrapper.chmod(0o755)
    subprocess.run(["bash", str(_SCRIPT), str(release), str(wrapper)], check=True)
    out = release / "sbom"

    python = json.loads((out / "python.cdx.json").read_text())
    assert python["bomFormat"] == "CycloneDX" and python["specVersion"] == "1.5"
    names = {c["name"] for c in python["components"]}
    exported = subprocess.run(
        [
            *uv,
            "export",
            "--frozen",
            "--quiet",
            "--format",
            "requirements.txt",
            "--no-emit-project",
            "--no-dev",
            "--extra",
            "server",
        ],
        cwd=release / "source",
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    installed = {
        line.split("==")[0].strip()
        for line in exported.splitlines()
        if "==" in line and not line.startswith((" ", "#"))
    }
    # Exactly the release's install: the server extra, not the test tools.
    assert installed <= names
    assert "psycopg" in names and "pytest" not in names

    frontend = json.loads((out / "frontend.cdx.json").read_text())
    assert frontend["bomFormat"] == "CycloneDX"
    scope = {c["name"]: c.get("scope") for c in frontend["components"]}
    package = json.loads((release / "source/svelte/package.json").read_text())
    # What the SPA bundles is required; what only builds it is optional. Every
    # runtime dependency is there: `npm sbom --omit dev` dropped clsx.
    for name in package["dependencies"]:
        assert scope.get(name) == "required", name
    for name in ("vite", "@sveltejs/kit"):
        assert scope.get(name) == "optional", name

    sums = dict(
        reversed(line.split()) for line in (out / "SHA256SUMS").read_text().splitlines()
    )
    for name in ("python.cdx.json", "frontend.cdx.json"):
        assert sums[name] == hashlib.sha256((out / name).read_bytes()).hexdigest()
