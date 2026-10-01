"""The loaders' reuse key follows the code they run, not the deployed commit.

A deploy that touches only the API, the frontend, the indicators or deploy
scripts must leave every loader's key unchanged, so the next run reuses its
output instead of rewriting identical data. An edit to anything a loader runs,
or a library upgrade, must change it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.loaders import _ingestion


@pytest.mark.unit
def test_loader_code_identity_covers_prep_code_and_nothing_else() -> None:
    src = Path(_ingestion.__file__).resolve().parents[2]
    reached = {p.relative_to(src).as_posix() for p in _ingestion.loader_code_files()}
    assert {
        "ghsci/loaders/builtins/raster_grid.py",
        "ghsci/loaders/builtins/sample_point.py",
        "ghsci/roi/_geometry.py",
        # The storage code, chosen at run time: both adapters and the shared
        # modules their reads and writes go through.
        "ghsci/storage/duckdb/columnar_apply.py",
        "ghsci_server/storage_postgres/columnar_apply.py",
        "ghsci/storage/curated_batch.py",
    } <= reached
    assert not any(
        p.startswith(
            (
                "ghsci/api/",
                # The kernels; the loaders do import the cancellation probe
                # (``indicators/_abort.py``), and that one counts.
                "ghsci/indicators/builtins/",
                "ghsci/orchestration/",
                "ghsci/workflow/",
            )
        )
        for p in reached
    )


@pytest.mark.unit
def test_library_versions_move_loader_code_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _ingestion.loader_code_version()
    _ingestion.loader_code_version.cache_clear()
    monkeypatch.setattr(_ingestion, "library_versions", lambda: "numpy=999")
    try:
        assert _ingestion.loader_code_version() != before
    finally:
        _ingestion.loader_code_version.cache_clear()
