from __future__ import annotations

from uuid import UUID

from ghsci.indicators.materialization import IndicatorMaterializationKey
from ghsci.storage.ids import IndicatorResultSetId, ProjectId, ScenarioId


def test_materialization_storage_uri_is_result_set_keyed() -> None:
    key = IndicatorMaterializationKey(
        project_id=ProjectId(UUID("00000000-0000-0000-0000-000000000001")),
        result_set_id=IndicatorResultSetId(
            UUID("00000000-0000-0000-0000-000000000002")
        ),
        indicator_slug="access_to_public_open_space",
        kind="geoparquet",
        network_mode="walking",
    )

    assert key.storage_uri() == (
        "projects/00000000-0000-0000-0000-000000000001/serving/indicators/"
        "00000000-0000-0000-0000-000000000002/geoparquet/result.parquet"
    )
    assert "access_to_public_open_space" not in key.storage_uri()


def test_materialization_metadata_preserves_canonical_source_identity() -> None:
    key = IndicatorMaterializationKey(
        project_id=ProjectId(UUID("00000000-0000-0000-0000-000000000001")),
        result_set_id=IndicatorResultSetId(
            UUID("00000000-0000-0000-0000-000000000002")
        ),
        indicator_slug="local_walkability",
        kind="pmtiles",
        network_mode="cycling",
        scenario_id=ScenarioId(UUID("00000000-0000-0000-0000-000000000003")),
    )

    assert key.file_asset_format() == "pmtiles"
    assert key.storage_uri().endswith("/pmtiles/result.pmtiles")
    assert key.file_asset_metadata() == {
        "role": "materialization",
        "source_table": "curated.indicator_result",
        "source_indicator_result_set_id": "00000000-0000-0000-0000-000000000002",
        "indicator_slug": "local_walkability",
        "materialization_kind": "pmtiles",
        "network_mode": "cycling",
        "scenario_id": "00000000-0000-0000-0000-000000000003",
        "crs": "EPSG:4326",
        "canonical_rows_authoritative": True,
    }
