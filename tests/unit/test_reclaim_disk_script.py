"""Offline disk-reclaim command (``scripts/reclaim_disk``).

A dry run against an empty data dir: proves the script gets past its setup
(lifecycle lock, ``StorageManager`` construction, global backend) and exits
clean — the call sites nothing else exercises.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import reclaim_disk


def test_dry_run_on_empty_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in {
        "GHSCI_STORAGE__DATA_DIR": str(tmp_path),
        "GHSCI_STORAGE__GLOBAL_DB_PATH": str(tmp_path / "global.duckdb"),
        "GHSCI_STORAGE__PROJECT_DB_DIR": str(tmp_path / "projects"),
        "GHSCI_STORAGE__UPLOADS_DIR": str(tmp_path / "uploads"),
    }.items():
        monkeypatch.setenv(key, value)
    assert reclaim_disk.main([]) == 0
    assert "DRY RUN" in capsys.readouterr().out
