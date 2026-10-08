"""What ``deploy/release.sh`` must be able to assert about a candidate.

``deploy/release.sh`` runs its candidate under ``env -i`` from ``/`` so every
relative default in ``DeploymentConfig`` lands somewhere harmless. An
**absolute** default defeats both: the candidate reads the real path on the
build host. ``auth.sentinel_path`` (``/opt/ghsci/.auth-enforced``) is how that
was found — with the mode cleared to ``disabled``, a box that had completed the
multi-user cutover failed every release build with "candidate died on startup".

So this pins the general rule rather than the one path: every absolute ``Path``
default in the settings tree must be pinned into ``$SMOKE_DIR`` by the smoke
block. Adding a new absolute default without pinning it fails here, not on a
production runner.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import BaseModel

from ghsci.settings.deployment import DeploymentConfig

_RELEASE_SH = Path(__file__).resolve().parents[2] / "deploy" / "release.sh"


def _absolute_path_settings() -> dict[str, Path]:
    """``GHSCI_SECTION__FIELD -> default`` for every absolute Path default."""

    found: dict[str, Path] = {}
    for section, field in DeploymentConfig.model_fields.items():
        model = field.annotation
        if not (isinstance(model, type) and issubclass(model, BaseModel)):
            continue
        for name, sub in model.model_fields.items():
            default = sub.default
            if isinstance(default, Path) and default.is_absolute():
                found[f"GHSCI_{section.upper()}__{name.upper()}"] = default
    return found


def test_every_absolute_default_is_pinned_into_the_smoke_dir() -> None:
    script = _RELEASE_SH.read_text()
    for variable in _absolute_path_settings():
        assert f'{variable}="$SMOKE_DIR/' in script, (
            f"{variable} has an absolute default, so `cd /` does not neutralise "
            "it and the release smoke test would read the live host's copy. Pin "
            "it into $SMOKE_DIR in the smoke block of deploy/release.sh."
        )


def test_the_sentinel_is_one_of_them() -> None:
    # Guards the guard: if the setting is ever renamed, the loop above would
    # pass vacuously on an empty set.
    assert "GHSCI_AUTH__SENTINEL_PATH" in _absolute_path_settings()


def test_the_deploy_lock_carries_the_server_driver() -> None:
    """`--extra server` in the release's export, and psycopg behind that extra.

    release.sh installs uv.lock's export with ``--require-hashes`` and then the
    wheel with ``--no-deps --no-index``: what is not exported is not in the
    release. An export without the extra builds a release that cannot run
    ``GHSCI_EDITION=server`` at all, and the failure lands at startup after a
    cutover rather than at build time.
    """

    script = _RELEASE_SH.read_text()
    export = script[script.index('uv" export --frozen') :]
    assert "--extra server" in export[: export.index(")")], (
        "release.sh exports uv.lock without --extra server — the next release "
        "cannot serve the Postgres edition."
    )
    lock = tomllib.loads((_RELEASE_SH.parents[1] / "uv.lock").read_text())
    (project,) = (p for p in lock["package"] if p["name"] == "ghsci")
    server = {dep["name"] for dep in project["optional-dependencies"]["server"]}
    assert "psycopg" in server, "uv.lock's server extra has no psycopg"


def test_every_packaged_sql_file_is_covered_by_package_data() -> None:
    """Migrations are data, and data ships only if pyproject says so.

    ``ghsci_server/storage_postgres/migrations`` was listed nowhere, so the
    wheel carried no Postgres schema and the adapter's
    ``resources.files(...)`` raised ``ModuleNotFoundError`` at the first
    connection. A source checkout cannot show this: there the directory is an
    implicit namespace package and everything resolves.
    """

    root = _RELEASE_SH.parents[1]
    config = tomllib.loads((root / "pyproject.toml").read_text())
    package_data = config["tool"]["setuptools"]["package-data"]

    covered: set[Path] = set()
    for package, globs in package_data.items():
        base = root / "src" / package.replace(".", "/")
        for pattern in globs:
            covered.update(base.glob(pattern))

    missing = sorted(
        path.relative_to(root)
        for path in (root / "src").rglob("*.sql")
        if path not in covered
    )
    assert not missing, (
        "these .sql files are in src/ but no package-data glob ships them, so "
        f"they are absent from the wheel: {missing}"
    )
