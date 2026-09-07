"""The reuse path must reproduce what the upstream produced — observations
included. It used to hand downstream loaders ``"observations": []``, which the
manifest's own ``observation_count`` contradicts. A canonical grid carries its
population ONLY as observations, so on every re-apply the sample-point loader
saw no population and dropped 100% of origins (the Milan failure)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.sample_point import SamplePointLoader
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.runner import LoaderRunner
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


@pytest.mark.unit
def test_rehydrated_result_carries_upstream_observations() -> None:
    cell = _cell()
    pop = _population(cell, 42.0)
    calls: list[dict[str, Any]] = []

    def list_current_observations(**kw: Any) -> list[ObservationRow]:
        calls.append(kw)
        return [pop]

    manifest = SimpleNamespace(
        feature_digests={},
        standardized_asset_json=None,
        raw_asset_json=None,
        produced_feature_types=["grid_cell"],
        batch_details_json={},
    )
    runner = object.__new__(LoaderRunner)
    runner._backend = SimpleNamespace(  # noqa: SLF001
        loader_manifest=SimpleNamespace(get_manifest=lambda _id: manifest),
        feature=SimpleNamespace(list_current_features=lambda **_kw: [cell]),
        observation=SimpleNamespace(
            list_current_observations=list_current_observations
        ),
    )
    runner._cache_enabled = False  # noqa: SLF001

    result = runner._rehydrate_reused_result(  # noqa: SLF001
        type("FakeGrid", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="raster_grid",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=uuid4(),
    )

    assert result is not None
    assert result.applied["features"] == [cell]
    assert result.applied["observations"] == [pop]
    # Listed WITHOUT an attribute key: the manifest does not record them.
    assert calls == [{"attribute_key": None, "feature_type_slug": "grid_cell"}]
    # And the layer that consumes it sees the population — the whole point.
    assert SamplePointLoader()._load_cell_population(result) == {cell.id: 42.0}  # noqa: SLF001
