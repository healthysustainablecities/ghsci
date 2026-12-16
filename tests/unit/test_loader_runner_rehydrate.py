"""The reuse path must reproduce what the upstream produced — observations
included. It used to hand downstream loaders ``"observations": []``, which the
manifest's own ``observation_count`` contradicts.

It must also refuse to reuse values that are no longer current: places can keep their
ids and lineage whatever the source, so a return to an earlier source (A -> B -> A)
found matching FEATURE digests and rehydrated B's values under A's identity. The
manifest therefore digests the observations too. (The grid's layers:
``tests/contract/test_population_layer_contract.py``.)"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.runner import LoaderRunner, _observation_pairs
from ghsci.storage.ids import DataSourceId, FeatureTypeId, IngestionRunId
from ghsci.storage.interfaces.feature import FeatureRow
from ghsci.storage.interfaces.observation import ObservationRow

_POINT_WKB_HEX = "0101000000000000000000F03F000000000000F03F"


def _area() -> FeatureRow:
    now = datetime.now(UTC)
    return FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="custom_area",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=_POINT_WKB_HEX,
        source_record_ref="north",
        attributes_json={},
        valid_from=now,
        valid_to=None,
        is_current=True,
        created_at=now,
    )


def _green(area: FeatureRow, value: float) -> ObservationRow:
    now = datetime.now(UTC)
    return ObservationRow(
        id=uuid4(),
        feature_id=area.id,
        source_id=area.source_id,
        ingestion_run_id=area.ingestion_run_id,
        attribute_key="green_share",
        value_type="numeric",
        value_numeric=value,
        unit="1",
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
_OBS_KEY = "observation:custom_area:green_share"


def _rehydrate(
    area: FeatureRow,
    row: ObservationRow,
    *,
    digests: dict[str, str],
    observation_count: int = 1,
    current_feature: str = "f",
    current_observation: str = "o",
) -> tuple[Any, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def list_current_observations(**kw: Any) -> list[ObservationRow]:
        calls.append(kw)
        return [row]

    manifest = SimpleNamespace(
        feature_digests=digests,
        feature_count=1,
        observation_count=observation_count,
        standardized_asset_json=None,
        raw_asset_json=None,
        produced_feature_types=["custom_area"],
        batch_details_json={},
    )
    runner = object.__new__(LoaderRunner)
    runner._backend = SimpleNamespace(  # noqa: SLF001
        loader_manifest=SimpleNamespace(get_manifest=lambda _id: manifest),
        feature=SimpleNamespace(
            list_current_features=lambda **_kw: [area],
            digest_current_features=lambda **_kw: current_feature,
        ),
        observation=SimpleNamespace(
            list_current_observations=list_current_observations,
            digest_current_observations=lambda **_kw: current_observation,
        ),
    )
    runner._backend.grid_layers = None  # noqa: SLF001 - no layer in the manifest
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
    area = _area()
    row = _green(area, 42.0)

    result, calls = _rehydrate(area, row, digests={"custom_area": "f", _OBS_KEY: "o"})

    assert result is not None
    assert calls == [], "observations are read when a consumer asks, not at reuse"
    assert result.applied["features"] == [area]
    assert result.applied["observations"] == [row]
    # Listed WITHOUT an attribute key: the manifest does not record them.
    assert calls == [{"attribute_key": None, "feature_type_slug": "custom_area"}]


@pytest.mark.unit
def test_reuse_is_refused_when_the_observations_changed_under_the_same_places() -> None:
    """A -> B -> A: the places (and so the feature digest) are unchanged, but B's
    observations replaced A's, so the digest recorded for A no longer matches."""
    area = _area()
    result, calls = _rehydrate(
        area,
        _green(area, 42.0),
        digests={"custom_area": "f", _OBS_KEY: "digest-when-A-was-written"},
        current_observation="digest-after-B",
    )

    assert result is None
    assert calls == []  # nothing was read back: the manifest was not trusted


@pytest.mark.unit
def test_reuse_is_refused_for_a_manifest_that_never_digested_its_observations() -> None:
    """Written before observations were digested: the stored values cannot be
    proved current, so recompute once (which rewrites the manifest)."""
    area = _area()
    result, _ = _rehydrate(
        area,
        _green(area, 42.0),
        digests={"custom_area": "f"},
        observation_count=16036,
    )

    assert result is None


@pytest.mark.unit
def test_a_manifest_with_no_observations_needs_no_observation_digest() -> None:
    area = _area()
    result, _ = _rehydrate(
        area, _green(area, 42.0), digests={"custom_area": "f"}, observation_count=0
    )

    assert result is not None


@pytest.mark.unit
def test_observation_pairs_name_the_type_and_attribute_of_every_write() -> None:
    # The columnar form has none.
    assert _observation_pairs(SimpleNamespace(), True) == set()

    row_batch = SimpleNamespace(
        features=[SimpleNamespace(id="a", type_slug="custom_area")],
        observations=[
            SimpleNamespace(feature_id="a", attribute_key="green_share"),
            SimpleNamespace(feature_id="a", attribute_key="area_km2"),
        ],
        # A key on the grid is a layer: its digest is the layers'.
        retired_observation_scopes=[("region", "green_share"), ("grid_cell", "lst_c")],
    )
    assert _observation_pairs(row_batch, False) == {
        ("custom_area", "green_share"),
        ("custom_area", "area_km2"),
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
