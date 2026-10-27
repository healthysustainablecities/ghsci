"""Tier 2 — the snapshot's layer files credit the generation's data: the run's
publisher reads the registry and hands it to the snapshot writer, which is part
of every indicator's code identity and so does not read it itself."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ghsci.catalog.attribution import Credit
from ghsci.orchestration.publication import RunArtifactPublisher, ServingArtifactConfig

pytestmark = pytest.mark.unit

_OSM = Credit(
    role="osm",
    name="OpenStreetMap",
    attribution="© OpenStreetMap contributors",
    licence="ODbL-1.0",
    licence_stated=True,
)


def test_the_publisher_hands_the_geometry_pass_the_generations_credits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    passes: list[tuple[str, Any]] = []
    read: list[Any] = []

    def materialize(**kw: Any) -> None:
        passes.append((kw["phase"], kw["layer_metadata"]))

    def read_credits(project_backend: Any, *, data_generation: str) -> list[Credit]:
        read.append((project_backend, data_generation))
        return [_OSM]

    monkeypatch.setattr(
        "ghsci.spatial.snapshots.materialize_generation_snapshots", materialize
    )
    monkeypatch.setattr("ghsci.catalog.attribution.read_credits", read_credits)
    project = object()
    publisher = RunArtifactPublisher(
        project_backend=project,
        artifact_root=tmp_path,
        config=ServingArtifactConfig(snapshots_enabled=True),
    )

    for phase in ("geometry", "results"):
        publisher._join(publisher._start_snapshot("gen", tmp_path, phase))

    (geometry, metadata), (results, nothing) = passes
    assert (geometry, results) == ("geometry", "results")
    assert json.loads(metadata["attribution"]) == [_OSM.model_dump(mode="json")]
    assert read == [(project, "gen")]  # once, for the pass that writes layers
    assert nothing is None
