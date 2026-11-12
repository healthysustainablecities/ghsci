"""The reuse path must reproduce what the upstream produced — observations
included. It used to hand downstream loaders ``"observations": []``, which the
manifest's own ``observation_count`` contradicts. A canonical grid carries its
population ONLY as observations, so on every re-apply the sample-point loader
saw no population and dropped 100% of origins (the Milan failure).

It must also refuse to reuse values that are no longer current. A canonical grid
keeps the same cells (same ids, same lineage) whatever the source, so a return to
an earlier source (A -> B -> A) found matching FEATURE digests and rehydrated B's
population under A's identity. The manifest therefore digests the observations
too."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.sample_point import SamplePointLoader
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.runner import LoaderRunner, _observation_pairs
from ghsci.storage.ids import DataSourceId, FeatureTypeId, IngestionRunId
from ghsci.storage.interfaces.feature import FeatureRow
from ghsci.storage.interfaces.observation import ObservationRow

_POINT_WKB_HEX = "0101000000000000000000F03F000000000000F03F"


def _cell() -> FeatureRow:
    now = datetime.now(UTC)
    return FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="grid_cell",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=_POINT_WKB_HEX,
        source_record_ref="cell_0_0",
        attributes_json={},  # canonical: nothing stamped
        valid_from=now,
        valid_to=None,
        is_current=True,
        created_at=now,
    )


def _population(cell: FeatureRow, value: float) -> ObservationRow:
    now = datetime.now(UTC)
    return ObservationRow(
        id=uuid4(),
        feature_id=cell.id,
        source_id=cell.source_id,
        ingestion_run_id=cell.ingestion_run_id,
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=value,
        unit="people",
        valid_from=now,
        is_current=True,
        created_at=now,
    )


_SPEC = LoaderSpec(
    provider="derived",
    integration_role="raster_grid",
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
)
_OBS_KEY = "observation:grid_cell:population_total"


def _rehydrate(
    cell: FeatureRow,
    pop: ObservationRow,
    *,
    digests: dict[str, str],
    observation_count: int = 1,
    current_feature: str = "f",
    current_observation: str = "o",
) -> tuple[Any, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def list_current_observations(**kw: Any) -> list[ObservationRow]:
        calls.append(kw)
        return [pop]

    manifest = SimpleNamespace(
        feature_digests=digests,
        feature_count=1,
        observation_count=observation_count,
        standardized_asset_json=None,
        raw_asset_json=None,
        produced_feature_types=["grid_cell"],
        batch_details_json={},
    )
    runner = object.__new__(LoaderRunner)
    runner._backend = SimpleNamespace(  # noqa: SLF001
        loader_manifest=SimpleNamespace(get_manifest=lambda _id: manifest),
        feature=SimpleNamespace(
            list_current_features=lambda **_kw: [cell],
            digest_current_features=lambda **_kw: current_feature,
        ),
        observation=SimpleNamespace(
            list_current_observations=list_current_observations,
            digest_current_observations=lambda **_kw: current_observation,
        ),
    )
    runner._cache_enabled = False  # noqa: SLF001
    result = runner._rehydrate_reused_result(  # noqa: SLF001
        type("FakeGrid", (), {}),
        spec=_SPEC,
        ingestion_run_id=uuid4(),
        params={},
        source_content_sha256=None,
    )
    return result, calls


@pytest.mark.unit
def test_rehydrated_result_carries_upstream_observations() -> None:
    cell = _cell()
    pop = _population(cell, 42.0)

    result, calls = _rehydrate(cell, pop, digests={"grid_cell": "f", _OBS_KEY: "o"})

    assert result is not None
    assert calls == [], "observations are read when a consumer asks, not at reuse"
    assert result.applied["features"] == [cell]
    assert result.applied["observations"] == [pop]
    # Listed WITHOUT an attribute key: the manifest does not record them.
    assert calls == [{"attribute_key": None, "feature_type_slug": "grid_cell"}]
    # And the layer that consumes it sees the population — the whole point.
    assert SamplePointLoader()._load_cell_population(result) == {cell.id: 42.0}  # noqa: SLF001


@pytest.mark.unit
def test_reuse_is_refused_when_the_observations_changed_under_the_same_cells() -> None:
    """A -> B -> A: the cells (and so the feature digest) are unchanged, but B's
    observations replaced A's, so the digest recorded for A no longer matches."""
    cell = _cell()
    result, calls = _rehydrate(
        cell,
        _population(cell, 42.0),
        digests={"grid_cell": "f", _OBS_KEY: "digest-when-A-was-written"},
        current_observation="digest-after-B",
    )

    assert result is None
    assert calls == []  # nothing was read back: the manifest was not trusted


@pytest.mark.unit
def test_reuse_is_refused_for_a_manifest_that_never_digested_its_observations() -> None:
    """Written before observations were digested: the stored values cannot be
    proved current, so recompute once (which rewrites the manifest)."""
    cell = _cell()
    result, _ = _rehydrate(
        cell,
        _population(cell, 42.0),
        digests={"grid_cell": "f"},
        observation_count=16036,
    )

    assert result is None


@pytest.mark.unit
def test_a_manifest_with_no_observations_needs_no_observation_digest() -> None:
    cell = _cell()
    result, _ = _rehydrate(
        cell, _population(cell, 42.0), digests={"grid_cell": "f"}, observation_count=0
    )

    assert result is not None


@pytest.mark.unit
def test_observation_pairs_name_the_type_and_attribute_of_every_write() -> None:
    columnar = SimpleNamespace(
        n_observations=3,
        features=SimpleNamespace(type_slug="grid_cell"),
        observations=SimpleNamespace(attribute_key="population_total"),
    )
    assert _observation_pairs(columnar, True) == {("grid_cell", "population_total")}
    assert _observation_pairs(SimpleNamespace(n_observations=0), True) == set()

    row_batch = SimpleNamespace(
        features=[SimpleNamespace(id="a", type_slug="grid_cell")],
        observations=[
            SimpleNamespace(feature_id="a", attribute_key="population_total"),
            SimpleNamespace(feature_id="a", attribute_key="area_km2"),
        ],
        retired_observation_scopes=[("region", "green_share")],
    )
    assert _observation_pairs(row_batch, False) == {
        ("grid_cell", "population_total"),
        ("grid_cell", "area_km2"),
        ("region", "green_share"),
    }
    # An observation on a feature this batch did not write: its type is unknown, so
    # no digest can be recorded and the manifest is never trusted.
    orphan = SimpleNamespace(
        features=[],
        observations=[
            SimpleNamespace(feature_id="z", attribute_key="population_total")
        ],
        retired_observation_scopes=[],
    )
    assert _observation_pairs(orphan, False) is None
