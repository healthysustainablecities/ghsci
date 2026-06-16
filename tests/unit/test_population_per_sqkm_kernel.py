"""Tier 2 — ``population_per_sqkm`` kernel against fabricated inputs.

Per ``15_TESTING.md`` Tier 2 ("functional core"): the kernel runs
without DB or filesystem, against typed Inputs that the worker would
otherwise build. Verifies golden density values for a known geometry
+ population pair.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import shapely.geometry  # type: ignore[import-untyped]
import shapely.wkb  # type: ignore[import-untyped]

from ghsci.indicators.builtins.population_per_sqkm import (
    compute_population_per_sqkm,
)
from ghsci.indicators.idl import IndicatorContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IndicatorResultSetId,
    IngestionRunId,
    ObservationId,
    ProjectId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureRow
from ghsci.storage.interfaces.observation import ObservationRow


def _make_cell(
    feat_id: FeatureId, bbox: tuple[float, float, float, float]
) -> FeatureRow:
    polygon = shapely.geometry.box(*bbox)
    wkb_hex = shapely.wkb.dumps(polygon).hex().upper()
    return FeatureRow(
        id=feat_id,
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="grid_cell",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=wkb_hex,
        source_record_ref=f"cell_{bbox[0]}_{bbox[1]}",
        attributes_json={},
        valid_from=datetime.now(UTC),
        is_current=True,
        created_at=datetime.now(UTC),
    )


def _make_observation(feat_id: FeatureId, value: float) -> ObservationRow:
    return ObservationRow(
        id=ObservationId(uuid4()),
        feature_id=feat_id,
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=value,
        unit="people",
        valid_from=datetime.now(UTC),
        is_current=True,
        created_at=datetime.now(UTC),
    )


def _make_ctx() -> IndicatorContext:
    return IndicatorContext(
        project_id=ProjectId(uuid4()),
        task_id=TaskId(uuid4()),
        result_set_id=IndicatorResultSetId(uuid4()),
        indicator_slug="population_per_sqkm",
        code_version="test",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        work_dir=Path("/tmp/work"),
        artifacts_dir=Path("/tmp/artifacts"),
    )


@pytest.mark.unit
def test_density_matches_geodesic_area_for_unit_square() -> None:
    """A 1°×1° cell at the equator has a known geodesic area
    ≈ 12,308.78 km² (WGS84). Population 12,308,778 → density ≈ 1000."""
    feat_id = FeatureId(uuid4())
    cells = [_make_cell(feat_id, (0.0, 0.0, 1.0, 1.0))]
    obs = [_make_observation(feat_id, 12_308_778.0)]

    rows = list(
        compute_population_per_sqkm(
            _make_ctx(), {"cells": cells, "pop": obs}, params={}
        )
    )
    assert len(rows) == 1
    [row] = rows
    assert row.feature_id == feat_id
    assert row.value is not None
    # Within 0.1% of the expected density (geodesic area ≈ 12,308.78
    # km²; 12,308,778 / 12,308.78 ≈ 1000.0).
    assert abs(row.value - 1000.0) / 1000.0 < 0.001
    assert row.quality_flag == "ok"
    assert "geodesic_area" in row.lineage_json["method"]


@pytest.mark.unit
def test_kernel_emits_one_row_per_observation() -> None:
    """4 cells, 4 observations → 4 result rows."""
    feat_ids = [FeatureId(uuid4()) for _ in range(4)]
    cells = [
        _make_cell(feat_ids[i], (i * 0.5, 0.0, (i + 1) * 0.5, 0.5)) for i in range(4)
    ]
    obs = [_make_observation(feat_ids[i], 100.0 * (i + 1)) for i in range(4)]

    rows = list(
        compute_population_per_sqkm(
            _make_ctx(), {"cells": cells, "pop": obs}, params={}
        )
    )
    assert len(rows) == 4
    assert {r.feature_id for r in rows} == set(feat_ids)


@pytest.mark.unit
def test_kernel_skips_observation_with_no_matching_cell() -> None:
    """Defensive — observation references a feature_id whose cell row
    isn't in inputs['cells']. Skip silently rather than raise."""
    real_id = FeatureId(uuid4())
    orphan_id = FeatureId(uuid4())
    cells = [_make_cell(real_id, (0.0, 0.0, 1.0, 1.0))]
    obs = [_make_observation(orphan_id, 500.0), _make_observation(real_id, 500.0)]

    rows = list(
        compute_population_per_sqkm(
            _make_ctx(), {"cells": cells, "pop": obs}, params={}
        )
    )
    assert {r.feature_id for r in rows} == {real_id}


@pytest.mark.unit
def test_kernel_skips_null_value_observations() -> None:
    """An observation with value_numeric=None doesn't produce a row
    (the kernel doesn't emit a quality_flag='null' fallback in v1)."""
    feat_id = FeatureId(uuid4())
    cells = [_make_cell(feat_id, (0.0, 0.0, 1.0, 1.0))]

    null_obs = ObservationRow(
        id=ObservationId(uuid4()),
        feature_id=feat_id,
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=None,
        quality_flag="null",
        unit="people",
        valid_from=datetime.now(UTC),
        is_current=True,
        created_at=datetime.now(UTC),
    )
    rows = list(
        compute_population_per_sqkm(
            _make_ctx(), {"cells": cells, "pop": [null_obs]}, params={}
        )
    )
    assert rows == []


@pytest.mark.unit
def test_kernel_is_deterministic() -> None:
    """Same inputs produce identical output — fingerprint reuse
    depends on this."""
    feat_id = FeatureId(uuid4())
    cells = [_make_cell(feat_id, (0.0, 0.0, 0.5, 0.5))]
    obs = [_make_observation(feat_id, 1234.5)]

    rows1 = list(
        compute_population_per_sqkm(
            _make_ctx(), {"cells": cells, "pop": obs}, params={}
        )
    )
    rows2 = list(
        compute_population_per_sqkm(
            _make_ctx(), {"cells": cells, "pop": obs}, params={}
        )
    )
    assert [r.value for r in rows1] == [r.value for r in rows2]


@pytest.mark.unit
def test_density_correct_at_high_latitude_reykjavik() -> None:
    """Pin the latitude-independence of geodesic area math: a 1°×1°
    cell at Reykjavik latitude (~64°N) has a much smaller geodesic
    area than at the equator (longitude lines converge near the pole),
    so the same population yields proportionally higher density.

    The cell from (-22.0, 64.0) to (-21.0, 65.0) — a 1° box centred
    near Reykjavik — has a geodesic area of ~5,389 km² (versus
    ~12,309 km² at the equator). Density of 100,000 people therefore
    lands near 18.56 people/km², not the ~8.12 it would land at if
    the kernel used naïve degree-as-metre math.

    This is the test that proves a "different city" — specifically a
    non-equatorial one — gets correct results out of the population
    pipeline. Closes the round-3 portability gate concern."""
    feat_id = FeatureId(uuid4())
    # 1° box near Reykjavik, ~5389 km² geodesic.
    cells = [_make_cell(feat_id, (-22.0, 64.0, -21.0, 65.0))]
    obs = [_make_observation(feat_id, 100_000.0)]

    rows = list(
        compute_population_per_sqkm(
            _make_ctx(), {"cells": cells, "pop": obs}, params={}
        )
    )
    [row] = rows
    assert row.value is not None
    # Expected density ~18.56 people/km² (100000 / 5389).
    assert 18.0 < row.value < 19.0, (
        f"density at 64°N is {row.value}; if it's near 8.12 the kernel "
        "is using degree-as-metre math (degenerate); if near 100,000 it's "
        "missing the area divisor entirely"
    )
