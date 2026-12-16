"""Tier 3 — a result names the rules and the software it was computed with.

Parametrized over the registered storage backends. A methodology's version name
does not identify its rules: ``legacy_v4_16`` gains a rule at every step of the
legacy parity plan, so two results labelled ``legacy_v4_16`` can have been
computed under different rules. Every result set therefore carries the SHA-256 of
the policy in force and the software versions it ran on, and an export of it says
both, so the two can be told apart from the export alone.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.indicators import IndicatorWorker, _input_fingerprint, indicator_registry
from ghsci.indicators import methodology as methodology_module
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import IndicatorContext, IndicatorResultRow, ObservationInput
from ghsci.indicators.methodology import (
    MethodologyPolicy,
    policy_sha256,
    resolve_methodology,
)
from tests._support.backends import ProjectFixture, open_backend, open_project
from tests._support.grid import write_grid, write_layer
from tests._support.workflow_plane import plane_with_project

_SLUG = "identity_probe"
_LABEL = f"legacy_v4_16 (26 of {len(fields(MethodologyPolicy)) - 1} aligned)"


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


@pytest.fixture
def seeded(backend_kind: str, tmp_path: Path) -> Iterator[tuple[Any, ProjectFixture]]:
    """A project with two grid cells and their population, and an
    indicator that reports each cell's value."""
    with open_backend(backend_kind, tmp_path) as backend:
        project = open_project(backend)
        handle = project.backend
        cells = write_grid(handle, {"cell-1": (0, 0), "cell-2": (0, 1)})
        write_layer(
            handle,
            "population_total",
            {cells["cell-1"]: 0.1, cells["cell-2"]: 2.5},
        )

        @indicator(
            slug=_SLUG,
            name="identity probe",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            unit="x",
            valid_min=0.0,
            valid_max=100.0,
            aggregation_method="mean",
            inputs={
                "obs": ObservationInput(
                    attribute_key="population_total",
                    feature_type_slug="grid_cell",
                    projection="values",
                )
            },
        )
        def _probe(
            ctx: IndicatorContext, inputs: dict[str, Any], params: Any
        ) -> Iterable[IndicatorResultRow]:
            for feature_id, value in inputs["obs"].items():
                yield IndicatorResultRow(feature_id=feature_id, value=value * 3.0)

        handle.indicator_catalog.sync(indicator_registry.to_manifest())
        yield backend, project


def _worker(project: ProjectFixture, tmp_path: Path) -> IndicatorWorker:
    return IndicatorWorker(
        project_backend=project.backend,
        project_id=project.project_id,
        config_snapshot_id=project.snapshot_id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "scratch",
    )


def _csv(
    client: TestClient, project: ProjectFixture, rsid: Any
) -> list[dict[str, str]]:
    response = client.get(
        f"/api/v1/projects/{project.project_id}/indicator-results/{rsid}/export",
        params={"format": "csv"},
    )
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.text)))


def _geojson(client: TestClient, project: ProjectFixture, rsid: Any) -> dict[str, Any]:
    response = client.get(
        f"/api/v1/projects/{project.project_id}/indicator-results/{rsid}/export",
        params={"format": "geojson"},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_two_results_with_one_label_and_different_rules_differ_in_their_export(
    seeded: tuple[Any, ProjectFixture],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The done-when of the run-identity step: same label, different rules, and
    an export alone tells the two results apart. The values stay bit-identical."""
    backend, project = seeded
    first = _worker(project, tmp_path).run_indicator(_SLUG, methodology="legacy_v4_16")

    # The next parity step changes one rule that is already aligned, so the label
    # and its "N of M aligned" stay the same. Editing ``methodology.py`` moves the
    # indicators' code identity, which is what makes that step recompute.
    before = resolve_methodology("legacy_v4_16")
    after = replace(before, destination_leg_cap_m=600.0)
    monkeypatch.setitem(methodology_module._POLICIES, "legacy_v4_16", after)  # noqa: SLF001
    monkeypatch.setattr(_input_fingerprint, "_shared_core_hash", lambda: "edited")
    second = _worker(project, tmp_path).run_indicator(_SLUG, methodology="legacy_v4_16")
    assert second.id != first.id

    plane = plane_with_project(tmp_path, project.project_id)
    client = TestClient(create_app(backend, control_plane=plane))
    one, two = _csv(client, project, first.id), _csv(client, project, second.id)
    assert {r["feature_id"]: r["value"] for r in one} == {
        r["feature_id"]: r["value"] for r in two
    }
    assert (
        {r["methodology"] for r in one} == {r["methodology"] for r in two} == {_LABEL}
    )
    assert {r["methodology_sha256"] for r in one} == {policy_sha256(before)}
    assert {r["methodology_sha256"] for r in two} == {policy_sha256(after)}

    a, b = _geojson(client, project, first.id), _geojson(client, project, second.id)
    labels = {d["result_set"]["methodology"]["label"] for d in (a, b)}
    assert labels == {_LABEL}
    assert a["result_set"]["methodology"]["policy_sha256"] == policy_sha256(before)
    assert b["result_set"]["methodology"]["policy_sha256"] == policy_sha256(after)
    assert a["result_set"]["software"]["numpy"]


@pytest.mark.parametrize("version", ["legacy_v0", "v1", "legacy_v4_16"])
def test_every_result_set_names_its_policy_and_software(
    seeded: tuple[Any, ProjectFixture], tmp_path: Path, version: str
) -> None:
    """``legacy_v0`` included, and without touching what identifies the result:
    its parameters still carry no ``methodology`` key, so its hashes and
    fingerprints are the ones it always had."""
    _, project = seeded
    rs = _worker(project, tmp_path).run_indicator(_SLUG, methodology=version)

    stamped = rs.lineage_json["methodology"]
    assert stamped["version"] == version
    assert stamped["policy_sha256"] == policy_sha256(resolve_methodology(version))
    assert ("methodology" in rs.parameters_json) is (version != "legacy_v0")
    software = rs.lineage_json["software"]
    assert software["numpy"] and software["duckdb"]
    for key in ("epsg", "typst", "tippecanoe", "duckdb_spatial_proj"):
        assert software[key], key
    # Neither GDAL nor GEOS inside DuckDB's spatial extension can be read at run
    # time, so both are recorded as unknown rather than guessed.
    assert software["duckdb_spatial_gdal"] == "unknown"
    assert software["duckdb_spatial_geos"] == "unknown"
    # Its own code, by the identity its reuse key hashes: what the impact
    # preview compares with the deployed code.
    spec = indicator_registry.get(_SLUG).__indicator_spec__
    assert rs.lineage_json["code"] == _input_fingerprint.indicator_code_version(spec)
