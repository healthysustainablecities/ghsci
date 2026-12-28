"""Tier 2 — the plumbing that asks the network loader for legacy GHSCI's build.

Legacy folds a directed OSMnx read into an undirected graph and drops short dead
ends (``_03``). ``legacy_fold`` on the network loader's parameters is the request;
the methodology policy (``network_construction``, ``network_dangle_prune_fraction``)
is the source; the resolver turns one into the other. ``legacy_v4_16`` is the shipped row that asks for it, so most of these
tests drive the resolver with it as shipped; the one that needs no prune length
patches a copy. Everything is inert for a project that does not ask: its parameter
dump, cache key and resolver output are pinned by ``test_network_identity_pins.py``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import uuid4

import pytest
import shapely.geometry as sg

from ghsci.indicators import methodology
from ghsci.loaders.builtins.network import (
    NetworkLoaderParams,
    _network_artifact_key,
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.orchestration import resolve_apply_args
from ghsci.settings import SamplePointsConfig, StreetNetworkConfig
from ghsci.spatial.network_versions import COLUMNAR_FOLD_VERSION
from ghsci.storage.ids import ProjectId
from ghsci.testing import (
    make_osm_source,
    make_population_source,
    make_project_config,
)
from tests._support.duckdb_backend import duckdb_backend

FEATURE_TYPE_ID = "00000000-0000-0000-0000-0000000000a1"
TARGET_CRS = "EPSG:32633"
_FOLD = {"dangle_prune_m": 15.0, "version": "legacy-fold-v1"}


def _params(**overrides: Any) -> NetworkLoaderParams:
    base: dict[str, Any] = {
        "feature_type_id": FEATURE_TYPE_ID,
        "target_crs": TARGET_CRS,
        "legacy_fold": _FOLD,
    }
    return NetworkLoaderParams(**{**base, **overrides})


# ---------------------------------------------------------------------------
# The parameter
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_fold_is_dumped_only_when_it_is_asked_for() -> None:
    ordinary = NetworkLoaderParams(feature_type_id=FEATURE_TYPE_ID)
    assert "legacy_fold" not in ordinary.model_dump()
    assert "legacy_fold" not in ordinary.model_dump(mode="json")
    assert "legacy_fold" not in ordinary.model_dump_json()
    folded = _params()
    assert folded.model_dump(mode="json")["legacy_fold"] == _FOLD
    assert folded.model_dump()["legacy_fold"] == {
        "dangle_prune_m": 15.0,
        "version": "legacy-fold-v1",
    }
    assert '"legacy_fold"' in folded.model_dump_json()


# ---------------------------------------------------------------------------
# Cache identity
# ---------------------------------------------------------------------------


def _key(params: NetworkLoaderParams) -> tuple[str, dict[str, Any]]:
    with mock.patch(
        "ghsci.loaders.builtins.network.version",
        lambda distribution: f"pin-{distribution}",
    ):
        return _network_artifact_key(
            input_pbf_sha256="a" * 64,
            region_polygon=sg.box(12.0, 44.0, 13.0, 45.0),
            guarded_polygon=sg.box(11.9, 43.9, 13.1, 45.1),
            target_crs=TARGET_CRS,
            params=params,
            profile=resolve_profile("ghsci_pedestrian"),
            osmnx_version="2.1.1",
        )


@pytest.mark.unit
def test_the_fold_is_part_of_the_cache_key_under_its_own_builder_version() -> None:
    plain_key, plain = _key(_params(legacy_fold=None))
    key, manifest = _key(_params())
    assert key != plain_key
    assert "legacy_fold" not in plain
    # Its own version, not ghsci's network builder's, so a change to that builder does
    # not re-key the fold. Nothing else about the manifest moves.
    assert manifest == {
        **plain,
        "builder_version": COLUMNAR_FOLD_VERSION,
        "legacy_fold": _FOLD,
    }


@pytest.mark.unit
def test_each_prune_length_and_the_unpruned_fold_are_different_networks() -> None:
    keys = {
        _key(_params(legacy_fold={"dangle_prune_m": length}))[0]
        for length in (None, 15.0, 20.0)
    }
    assert len(keys) == 3


# ---------------------------------------------------------------------------
# The resolver
# ---------------------------------------------------------------------------


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as db:
        yield db.open_project_backend(ProjectId(uuid4()))


def _network_params(
    backend: Any,
    *,
    street_network: StreetNetworkConfig | None = None,
    sample_points: SamplePointsConfig | None = None,
) -> dict[str, Any]:
    overrides: dict[str, Any] = {"methodology": "legacy_v4_16"}
    if street_network is not None:
        overrides["street_network"] = street_network
    if sample_points is not None:
        overrides["sample_points"] = sample_points
    cfg = make_project_config(
        osm=make_osm_source(),
        population=make_population_source(
            params={"source_path": "pop.tif", "validate_as_cog": False}
        ),
        **overrides,
    )
    args = resolve_apply_args(cfg, backend)
    return dict(args.params_by_role["network"])


@pytest.mark.unit
def test_the_prune_length_is_the_policy_fraction_of_the_sample_interval(
    project_backend: Any,
) -> None:
    network = _network_params(
        project_backend, sample_points=SamplePointsConfig(interval_m=40.0)
    )
    assert network["legacy_fold"]["dangle_prune_m"] == 20.0


@pytest.mark.unit
def test_no_prune_fraction_is_a_fold_without_pruning(
    project_backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    shipped = methodology._POLICIES["legacy_v4_16"]
    monkeypatch.setitem(
        methodology._POLICIES,
        "legacy_v4_16",
        dataclasses.replace(shipped, network_dangle_prune_fraction=None),
    )
    assert _network_params(project_backend)["legacy_fold"]["dangle_prune_m"] is None


@pytest.mark.unit
def test_the_projects_street_network_settings_reach_the_fold(
    project_backend: Any,
) -> None:
    network = _network_params(
        project_backend,
        street_network=StreetNetworkConfig(
            profile="walking", simplify=False, connection_threshold=5
        ),
    )
    assert network["legacy_fold"] == _FOLD
    assert network["profile"] == "walking"
    assert network["apply_osmnx_simplify"] is False
    assert network["connection_threshold"] == 5
    # The loader takes what the resolver hands over.
    NetworkLoaderParams.model_validate(network)


@pytest.mark.unit
@pytest.mark.parametrize(
    "version,required", [("legacy_v4_16", True), ("legacy_v0", False)]
)
def test_only_the_network_policy_can_require_osm_bounds(
    project_backend: Any, version: str, required: bool
) -> None:
    cfg = make_project_config(
        methodology=version,
        osm=make_osm_source(params={"require_network_coverage": not required}),
        population=make_population_source(
            params={"source_path": "pop.tif", "validate_as_cog": False}
        ),
    )
    params = resolve_apply_args(cfg, project_backend).params_by_role["osm"]
    assert params.get("require_network_coverage", False) is required
    if not required:
        assert "require_network_coverage" not in params
