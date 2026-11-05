"""Tier 2 — a phase's fingerprint follows its nodes' settings identities.

Two directions, over drawn pairs of project settings:

- Whatever a run would key a node on differently (a loader's params as its reuse
  key takes them, plus what names its source; an indicator's effective params)
  moves that phase's digest. Otherwise the freshness oracle would call a phase
  current that a run would rebuild, and ``nothing_to_do`` would refuse the run.
- When no node of a phase is asked for anything different, its digest stays:
  a setting that feeds none of them no longer marks it out of date.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from ghsci.api.analysis_state import compute_fingerprints
from ghsci.indicators.config import indicator_settings_identities
from ghsci.loaders._ingestion import _SOURCE_PARAMS, params_for_key
from ghsci.orchestration.resolver.apply_resolution import (
    _SETTINGS_ONLY_IDS,
    _shape_apply_args,
    loader_settings_identities,
)
from ghsci.orchestration.resolver.source_canonicalization import (
    validate_static_apply_config,
)
from ghsci.settings import ProjectConfig, RegionFromBounds
from ghsci.settings.accessibility import (
    AccessScoresConfig,
    OpenSpaceConfig,
    SamplePointsConfig,
)
from ghsci.settings.aggregation import (
    CanonicalGridAggregation,
    LegacyGridAggregation,
    RegularGridAggregation,
)
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.settings.indicators import IndicatorSettings
from ghsci.settings.metadata import DatasetMetadata
from ghsci.settings.population import PopulationConfig
from ghsci.settings.reporting import ReportingConfig
from ghsci.settings.street_network import StreetNetworkConfig
from ghsci.settings.threshold import Threshold
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit

_BASE = make_project_config()

# Each section's alternatives, some feeding a loader or an indicator and some
# (a display threshold, a citation, the report) feeding none.
_SECTIONS: dict[str, st.SearchStrategy[Any]] = {
    "region": st.sampled_from(
        [_BASE.region, RegionFromBounds(bbox=(0.0, 0.0, 0.4, 0.3))]
    ),
    "target_year": st.sampled_from([_BASE.target_year, 2020]),
    "methodology": st.sampled_from(["legacy_v0", "v1", "legacy_v4_16"]),
    "sample_points": st.sampled_from(
        [SamplePointsConfig(), SamplePointsConfig(interval_m=50.0)]
    ),
    "street_network": st.sampled_from(
        [StreetNetworkConfig(), StreetNetworkConfig(simplify=False)]
    ),
    "aggregation": st.sampled_from(
        [
            LegacyGridAggregation(method="legacy_grid"),
            RegularGridAggregation(),
            RegularGridAggregation(grid_size_m=250.0),
            CanonicalGridAggregation(method="canonical"),
        ]
    ),
    "population": st.sampled_from(
        [
            PopulationConfig(),
            PopulationConfig(round_value=True),
            PopulationConfig(threshold=Threshold(enabled=True, value=25.0)),
        ]
    ),
    "open_space": st.sampled_from(
        [
            OpenSpaceConfig(),
            OpenSpaceConfig(threshold=Threshold(enabled=True, value=5e3)),
        ]
    ),
    "custom_areas": st.sampled_from(
        [
            None,
            CustomAreasConfig(path="/uploads/areas.gpkg"),
            CustomAreasConfig(path="/uploads/areas.gpkg", name_column="barrio"),
        ]
    ),
    "green_space": st.sampled_from(
        [GreenSpaceConfig(), GreenSpaceConfig(ndvi_threshold=0.3)]
    ),
    "access_scores": st.sampled_from(
        [AccessScoresConfig(), AccessScoresConfig(scoring="soft_threshold")]
    ),
    # One indicator's own setting, so a single node can differ alone.
    "indicators": st.sampled_from(
        [
            IndicatorSettings(),
            IndicatorSettings(
                overrides={"sp_access_convenience_score": {"threshold_m": 800}}
            ),
        ]
    ),
    "reporting": st.sampled_from(
        [ReportingConfig(), ReportingConfig(doi="10.0000/example")]
    ),
    "osm_citation": st.sampled_from(["OpenStreetMap", "OSM, retitled"]),
}


def _with(config: ProjectConfig, name: str, value: Any) -> ProjectConfig:
    if name != "osm_citation":
        return config.model_copy(update={name: value})
    osm = config.sources.osm.model_copy(
        update={
            "metadata": DatasetMetadata(title=value, license="ODbL", citations=[value])
        }
    )
    return config.model_copy(
        update={"sources": config.sources.model_copy(update={"osm": osm})}
    )


@st.composite
def _pairs(draw: st.DrawFn) -> tuple[ProjectConfig, ProjectConfig]:
    """Some project, and the same project with ONE section changed: a pair that
    differs in many sections at once would move every digest whatever it hashed."""
    config = _BASE
    for name, strategy in _SECTIONS.items():
        if draw(st.booleans()):
            config = _with(config, name, draw(strategy))
    name = draw(st.sampled_from(sorted(_SECTIONS)))
    other = _with(config, name, draw(_SECTIONS[name]))
    assume(other != config)
    return config, other


def _run_keys(config: ProjectConfig) -> dict[str, Any]:
    """What a run keys each loader on, minus what only a run can read (the bytes'
    digest, the upstreams' outputs): its params as the reuse key takes them, and
    what names its source, which the digest stands for."""
    args = _shape_apply_args(
        config,
        _SETTINGS_ONLY_IDS,
        validate_static_apply_config(config),
        population_cache_dir="<cache>",
        gtfs_cache_dir="<cache>",
        transitland_api_key=None,
        network_builder_backend=None,
    )
    keys = {}
    for cls in args.loader_classes:
        role = cls.__loader_spec__.integration_role
        params = args.params_by_role[role]
        keys[role] = (
            params_for_key(cls, params),
            {k: params.get(k) for k in sorted(_SOURCE_PARAMS)},
        )
    return keys


@given(_pairs())
def test_a_phase_digest_moves_exactly_with_its_nodes(
    pair: tuple[ProjectConfig, ProjectConfig],
) -> None:
    a, b = pair
    try:
        loaders_a, loaders_b = (
            loader_settings_identities(a),
            loader_settings_identities(b),
        )
    except UnresolvableConfigError:
        assume(False)
    fa, fb = compute_fingerprints(a), compute_fingerprints(b)

    if _run_keys(a) != _run_keys(b):
        assert fa.map_layers != fb.map_layers
    if loaders_a == loaders_b and a.methodology == b.methodology:
        assert fa.map_layers == fb.map_layers

    nodes_a, nodes_b = (
        indicator_settings_identities(a),
        indicator_settings_identities(b),
    )
    same_mode = a.street_network.profile == b.street_network.profile
    if nodes_a != nodes_b or not same_mode:
        assert fa.indicators != fb.indicators
    else:
        assert fa.indicators == fb.indicators
