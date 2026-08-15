# ruff: noqa: F811
"""Pre-emit threshold == Filter-phase threshold, exactly (plan P4 gate, D4).

The array-ops raster path may drop sub-threshold cells before emitting; the
result must equal running the unthresholded derive through the loader's own
``build_filters`` ThresholdFilter. Covered: numeric compare, ``round_value``,
``"zero"``-policy NaN cells (compare 0.0 numerically), ``"missing"``-policy
NaN cells under both ``on_missing`` settings, ``"error"`` still raising on
the first offending pixel, and the legacy path + filter end-state equality.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.loaders.builtins._raster_grid_core import (
    _iterate_pixels_arrayops,
    _iterate_pixels_stripewise,
)
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.filters import apply_filters
from ghsci.loaders.types import CuratedWriteBatch
from tests.unit.test_raster_arrayops_parity import (
    ANALYSIS,
    REGION,
    _ctx,
    _params,
    raster_4326,  # noqa: F401
)


def _run(
    fn: Any, params: Any, tmp: Path, ctx: Any = None, analysis_id: Any = None
) -> tuple[list, list, list]:
    ctx = ctx if ctx is not None else _ctx(params, tmp)
    return fn(
        ctx,
        params,
        REGION,
        UUID(params.feature_type_id),
        uuid4(),
        analysis_region_polygon_4326=ANALYSIS,
        analysis_region_id=analysis_id if analysis_id is not None else uuid4(),
    )


def _filtered(params: Any, triple: tuple[list, list, list]) -> CuratedWriteBatch:
    batch = CuratedWriteBatch(
        features=triple[0], observations=triple[1], relationships=triple[2]
    )
    return apply_filters(batch, RasterGridLoader.build_filters(params.model_dump()))


def _assert_same(
    premask: tuple[list, list, list], reference: CuratedWriteBatch
) -> None:
    pf, po, pr = premask
    assert len(pf) == len(reference.features) > 0
    for x, y in zip(pf, reference.features, strict=True):
        assert x.model_dump() == y.model_dump()
    for x, y in zip(po, reference.observations, strict=True):
        assert x.model_dump() == y.model_dump()
    for x, y in zip(pr, reference.relationships, strict=True):
        assert x.model_dump() == y.model_dump()


THRESHOLD = {"enabled": True, "value": 900.0, "on_missing": "drop"}


def test_premask_equals_filtered_unthresholded(
    raster_4326: str,
    tmp_path: Path,
) -> None:
    on = _params(raster_4326, threshold=THRESHOLD)
    off = _params(raster_4326)
    # Same feature_type/ctx ids so outputs are comparable field-for-field.
    off = off.model_copy(update={"feature_type_id": on.feature_type_id})
    ctx = _ctx(on, tmp_path)
    aid = uuid4()
    masked = _run(_iterate_pixels_arrayops, on, tmp_path, ctx, aid)
    unfiltered = _run(_iterate_pixels_arrayops, off, tmp_path, ctx, aid)
    assert len(masked[0]) < len(unfiltered[0])
    _assert_same(masked, _filtered(on, unfiltered))


def test_premask_equals_legacy_plus_filter(
    raster_4326: str,
    tmp_path: Path,
) -> None:
    on = _params(raster_4326, threshold=THRESHOLD)
    ctx = _ctx(on, tmp_path)
    aid = uuid4()
    masked = _run(_iterate_pixels_arrayops, on, tmp_path, ctx, aid)
    legacy = _run(_iterate_pixels_stripewise, on, tmp_path, ctx, aid)
    _assert_same(masked, _filtered(on, legacy))


@pytest.mark.parametrize("round_value", [False, True])
def test_premask_round_value(
    raster_4326: str,
    tmp_path: Path,
    round_value: bool,
) -> None:
    on = _params(raster_4326, threshold=THRESHOLD, round_value=round_value)
    ctx = _ctx(on, tmp_path)
    aid = uuid4()
    masked = _run(_iterate_pixels_arrayops, on, tmp_path, ctx, aid)
    legacy = _run(_iterate_pixels_stripewise, on, tmp_path, ctx, aid)
    _assert_same(masked, _filtered(on, legacy))


@pytest.mark.parametrize("on_missing", ["drop", "keep"])
def test_premask_missing_policy(
    raster_4326: str,
    tmp_path: Path,
    on_missing: str,
) -> None:
    """NaN cells inside the analysis region carry a None value under
    ``"missing"`` — the mask must follow ``on_missing`` exactly as the
    ThresholdFilter would."""
    on = _params(
        raster_4326,
        nodata_policy="missing",
        threshold={"enabled": True, "value": 900.0, "on_missing": on_missing},
    )
    ctx = _ctx(on, tmp_path)
    aid = uuid4()
    masked = _run(_iterate_pixels_arrayops, on, tmp_path, ctx, aid)
    legacy = _run(_iterate_pixels_stripewise, on, tmp_path, ctx, aid)
    _assert_same(masked, _filtered(on, legacy))
    null_obs = sum(1 for o in masked[1] if o.quality_flag == "null")
    assert (null_obs > 0) == (on_missing == "keep")


def test_zero_policy_nan_cells_follow_numeric_compare(
    raster_4326: str,
    tmp_path: Path,
) -> None:
    """Under ``"zero"`` an in-region NaN cell is stamped 0.0 — numeric, so
    the threshold drops it at value>=1 and keeps it at value<=0 (never the
    on_missing path)."""
    kept = _run(
        _iterate_pixels_arrayops,
        _params(
            raster_4326,
            threshold={"enabled": True, "value": 0.0, "on_missing": "drop"},
        ),
        tmp_path,
    )
    dropped = _run(
        _iterate_pixels_arrayops,
        _params(
            raster_4326,
            threshold={"enabled": True, "value": 1.0, "on_missing": "drop"},
        ),
        tmp_path,
    )
    zero_vals_kept = sum(
        1 for f in kept[0] if f.attributes_json["population_total"] == 0.0
    )
    zero_vals_dropped = sum(
        1 for f in dropped[0] if f.attributes_json["population_total"] == 0.0
    )
    assert zero_vals_kept > 0
    assert zero_vals_dropped == 0


def test_error_policy_still_raises_first_pixel_with_threshold(
    raster_4326: str,
    tmp_path: Path,
) -> None:
    on = _params(raster_4326, nodata_policy="error", threshold=THRESHOLD)
    refs = []
    for fn in (_iterate_pixels_stripewise, _iterate_pixels_arrayops):
        with pytest.raises(ValueError) as exc:
            _run(fn, on, tmp_path)
        refs.append(str(exc.value).split("'")[1])
    assert refs[0] == refs[1]
    assert refs[0].startswith("px_")
