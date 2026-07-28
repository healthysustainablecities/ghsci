"""Offline physical-reset command (``scripts/reset_data``).

Covers the deletion contract + its guards: a dry run changes nothing, a held
shared lifecycle lock (a running API/worker) refuses the exclusive lock, and
``--yes`` physically removes every offline target while the lifecycle lock FILE
survives (it is coordination metadata, not data).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.storage.lifecycle_lock import LifecycleLock, lifecycle_lock_path
from scripts import reset_data


def _seed_env(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    for key, value in {
        "GHSCI_STORAGE__DATA_DIR": str(root),
        "GHSCI_STORAGE__GLOBAL_DB_PATH": str(root / "global.duckdb"),
        "GHSCI_STORAGE__PROJECT_DB_DIR": str(root / "projects"),
        "GHSCI_STORAGE__UPLOADS_DIR": str(root / "uploads"),
        "GHSCI_LINEAGE__FILE_PATH": str(root / "logs"),
    }.items():
        monkeypatch.setenv(key, value)
    for rel in (
        "cache/osm/x.bin",
        "scratch/run/w.log",
        "staging/s",
        "artifacts/pid/g.bin",
        "projects/pid/project.duckdb",
        "uploads/u.tif",
        "logs/run.jsonl",
        "global.duckdb",
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")


def test_dry_run_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_env(monkeypatch, tmp_path)
    assert reset_data.main([]) == 1  # no --yes → dry run
    assert (tmp_path / "global.duckdb").exists()
    assert (tmp_path / "uploads" / "u.tif").exists()


def test_refuses_while_lifecycle_lock_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_env(monkeypatch, tmp_path)
    holder = LifecycleLock.for_global_db(tmp_path / "global.duckdb")
    holder.acquire_shared()  # stands in for a running API/worker
    try:
        assert reset_data.main(["--yes"]) == 3
        assert (tmp_path / "global.duckdb").exists()  # nothing deleted
    finally:
        holder.release()


def test_yes_removes_everything_but_keeps_lock_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_env(monkeypatch, tmp_path)
    assert reset_data.main(["--yes"]) == 0
    for gone in ("global.duckdb", "projects", "uploads", "cache", "scratch", "logs"):
        assert not (tmp_path / gone).exists(), gone
    # The advisory lock file is coordination metadata — never removed by reset.
    assert lifecycle_lock_path(tmp_path / "global.duckdb").exists()
