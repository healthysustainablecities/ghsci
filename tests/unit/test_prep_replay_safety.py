"""Benchmark utilities must never replace operator data."""

from pathlib import Path
from typing import Any

import pytest

from tests.perf import prep_replay


@pytest.mark.parametrize(
    "damage", ["escaped", "missing", "size", "checksum", "symlink"]
)
def test_fixture_preflight_rejects_bad_payloads(tmp_path: Path, damage: str) -> None:
    import hashlib
    import json

    root = tmp_path / "fixture"
    root.mkdir()
    payload = root / "data"
    payload.write_bytes(b"frozen")
    member = {
        "path": "data",
        "size_bytes": 6,
        "sha256": hashlib.sha256(b"frozen").hexdigest(),
    }
    manifest = tmp_path / "manifest.json"
    if damage == "escaped":
        member["path"] = "../outside"
    elif damage == "missing":
        payload.unlink()
    elif damage == "size":
        payload.write_bytes(b"small")
    elif damage == "checksum":
        payload.write_bytes(b"broken")
    else:
        target = tmp_path / "target"
        payload.rename(target)
        payload.symlink_to(target)
    manifest.write_text(json.dumps({"project_id": "project", "files": [member]}))
    with pytest.raises(ValueError):
        prep_replay._preflight_fixture(root, manifest, "project")


@pytest.mark.parametrize(
    "target",
    [
        "postgres",
        "ghsci",
        "ghsci_loader_bench_",
        'ghsci_loader_bench_x";DROP DATABASE x',
    ],
)
def test_clone_rejects_unowned_targets_before_connect(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("must reject target before connecting")

    monkeypatch.setattr(prep_replay.psycopg, "connect", forbidden)
    with pytest.raises(ValueError):
        prep_replay._clone("postgresql://localhost", "seed", target)


def test_catalog_backup_sees_wal_commits(tmp_path: Path) -> None:
    import sqlite3  # noqa: TID251 - testing an isolated benchmark catalog backup

    original = tmp_path / "global.sqlite"
    with sqlite3.connect(original) as source:
        source.execute("PRAGMA journal_mode=WAL")
        source.execute(
            "CREATE TABLE projects(id TEXT PRIMARY KEY, codename TEXT, name TEXT, created_at TEXT)"
        )
        source.execute("INSERT INTO projects VALUES('original', 'a', 'a', 'today')")
        source.commit()
        destination = tmp_path / "copy" / "catalog.sqlite"
        prep_replay._catalog(destination, "benchmark", tmp_path)
        with sqlite3.connect(destination) as copied:
            assert copied.execute("SELECT count(*) FROM projects").fetchone() == (2,)
        assert source.execute("SELECT count(*) FROM projects").fetchone() == (1,)
