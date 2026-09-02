"""The append-only recorder's refusals, tested directly.

The recorder is the write path for the manifests the checksum tests enforce.
If its edit detection breaks, edit-and-restamp becomes one command again —
exactly the bypass #293 used. These tests drive it against throwaway series.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

import scripts.record_migration_checksums as recorder

pytestmark = pytest.mark.unit


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def series(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "migrations"
    root.mkdir()
    (root / "0001_a.sql").write_text("CREATE TABLE a (x INT);\n")
    manifest = root / "CHECKSUMS.txt"
    manifest.write_text("# header\n")
    monkeypatch.setattr(recorder, "SERIES", ((manifest, root),))
    monkeypatch.setattr(recorder, "_REPO", tmp_path)
    return root


def test_appends_new_rows_and_is_idempotent(series: Path) -> None:
    assert recorder.main() == 0
    manifest = (series / "CHECKSUMS.txt").read_text()
    assert f"{_digest('CREATE TABLE a (x INT);' + chr(10))}  0001_a.sql" in manifest

    (series / "0002_b.sql").write_text("CREATE TABLE b (y INT);\n")
    assert recorder.main() == 0
    lines = (series / "CHECKSUMS.txt").read_text().splitlines()
    assert sum("0001_a.sql" in ln for ln in lines) == 1
    assert sum("0002_b.sql" in ln for ln in lines) == 1

    before = (series / "CHECKSUMS.txt").read_text()
    assert recorder.main() == 0  # idempotent: no growth, no rewrite
    assert (series / "CHECKSUMS.txt").read_text() == before


def test_refuses_to_restamp_an_edited_migration(series: Path) -> None:
    assert recorder.main() == 0
    recorded = (series / "CHECKSUMS.txt").read_text()

    (series / "0001_a.sql").write_text("CREATE TABLE a (x INT, z INT);\n")
    assert recorder.main() == 1
    assert (series / "CHECKSUMS.txt").read_text() == recorded  # untouched


def test_refuses_to_drop_a_recorded_migration(series: Path) -> None:
    assert recorder.main() == 0
    recorded = (series / "CHECKSUMS.txt").read_text()

    (series / "0001_a.sql").unlink()
    assert recorder.main() == 1
    assert (series / "CHECKSUMS.txt").read_text() == recorded
