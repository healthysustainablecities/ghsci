from __future__ import annotations

from typing import Any, Dict

import geopandas as gpd
from shapely.geometry import box

from ghsci.spatial.indicators import (
    instantiate_indicator,
    list_indicators,
    get_indicator_schema,
    indicator,
    IndicatorMetadata,
)
from ghsci.spatial.indicators.compute import compute_indicator
from ghsci.spatial.indicators.result import IndicatorResult





def test_indicator_decorator_and_compute_indicator(tmp_path):
    @indicator(
        id='unit_test_indicator_deco',
        name='Indicator Deco',
        units='unit',
        defaults={'alpha': 1},
        layers=[],
    )
    def _compute_deco(layers: Dict[str, Any], **kwargs):
        return gpd.GeoDataFrame({
            'unit_id': ['u0', 'u1'],
            'score': [10.0, 20.0],
            'geometry': [box(0, 0, 1, 1), box(1, 0, 2, 1)],
        }, crs='EPSG:4326')

    res = compute_indicator(
        'unit_test_indicator_deco',
        overrides={'alpha': 2},
        geometry=box(0, 0, 2, 1),
        crs='EPSG:4326',
    )
    assert isinstance(res, IndicatorResult)
    assert res.id == 'unit_test_indicator_deco'
    assert res.parameters['alpha'] == 2
    assert hasattr(res, 'payload')
    assert len(res.payload) == 2

    # validate and save
    v = res.validate(expected_columns=['unit_id', 'score'])
    assert v['is_valid'] is True
    p = res.save(tmp_path)
    assert p.exists()


