"""``legacy_runs.legacy_cells`` reads the downloads the run kept, not a folder of its own."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.testing import legacy_runs


def test_legacy_cells_reads_the_runs_own_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders import pins
    from ghsci.loaders.builtins import _urban_heat_legacy, urban_heat

    seen: dict[str, Any] = {}
    monkeypatch.setattr(pins, "pinned_sources_for", lambda **_: {})
    monkeypatch.setattr(
        urban_heat.UrbanHeatLoader, "source_selector", classmethod(lambda cls, p: {})
    )
    monkeypatch.setattr(
        urban_heat.UrbanHeatLoaderParams,
        "model_validate",
        classmethod(lambda cls, p: p),
    )
    monkeypatch.setattr(
        _urban_heat_legacy,
        "legacy_run",
        lambda ctx, *_: seen.setdefault("cache", ctx.cache_dir),
    )
    shared = tmp_path / "shared"
    run = legacy_runs.LayerRun(
        results={"urban_heat": SimpleNamespace(params={}, ingestion_run_id=uuid4())},  # type: ignore[dict-item]
        seconds={},
        reused={},
        project_id=str(uuid4()),
        cache_dir=shared,
    )
    legacy_runs.legacy_cells(run, tmp_path / "city")
    assert seen["cache"] == shared
