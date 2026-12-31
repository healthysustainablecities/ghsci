"""The storage engine must place a point where pyproj does, or the write is refused."""

from __future__ import annotations

import math

import pytest
from pyproj import Geod, Transformer

from ghsci.storage._crs_agreement import (
    ENGINE_AGREEMENT_M,
    StorageCrsMismatchError,
    require_engine_agreement,
)

pytestmark = pytest.mark.unit

_CRS = "EPSG:32628"
_XY = (458000.0, 3109000.0)
_LONLAT = Transformer.from_crs(_CRS, "EPSG:4326", always_xy=True).transform(*_XY)


def _moved(metres: float) -> tuple[float, float]:
    lon, lat, _ = Geod(ellps="WGS84").fwd(*_LONLAT, 90.0, metres)
    return lon, lat


@pytest.mark.parametrize("metres", [0.0, ENGINE_AGREEMENT_M / 2])
def test_an_engine_that_agrees_passes(metres: float) -> None:
    require_engine_agreement(_CRS, _XY, _moved(metres))


def test_a_point_two_centimetres_away_is_refused_with_the_distance() -> None:
    with pytest.raises(StorageCrsMismatchError, match=r"EPSG:32628.*0\.02 m.*UTM"):
        require_engine_agreement(_CRS, _XY, _moved(0.02))


@pytest.mark.parametrize("answer", [None, (math.inf, math.inf), (math.nan, 0.0)])
def test_an_engine_without_an_answer_is_refused(
    answer: tuple[float, float] | None,
) -> None:
    with pytest.raises(StorageCrsMismatchError, match=r"EPSG:32628.*UTM"):
        require_engine_agreement(_CRS, _XY, answer)
