"""Tier 2 — the plumbing that asks the network loader for legacy GHSCI's build.

Legacy folds a directed OSMnx read into an undirected graph and drops short dead
ends (``_03``). ``legacy_fold`` on the network loader's parameters is the request;
the methodology policy (``network_construction``, ``network_dangle_prune_fraction``)
is the source; the resolver turns one into the other and picks the only builder that
can do it. ``legacy_v4_16`` is the shipped row that asks for it, so most of these
tests drive the resolver with it as shipped; the one that needs no prune length
patches a copy. Everything is inert for a project that does not ask: its parameter
dump, cache key and resolver output are pinned by ``test_network_identity_pins.py``.
"""

from __future__ import annotations

import dataclasses
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal
from unittest import mock
from uuid import uuid4

import pytest
import shapely.geometry as sg
from pydantic import ValidationError

from ghsci.indicators import methodology
from ghsci.loaders.builtins.network import (
    LEGACY_FOLD_BACKEND,
    NETWORK_BUILDER_VERSION,
    LegacyFoldSpec,
    NetworkLoaderParams,
    _network_artifact_key,
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.orchestration import resolve_apply_args
from ghsci.settings import SamplePointsConfig, StreetNetworkConfig
from ghsci.settings.deployment import DeploymentConfig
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
_RESOLVER_LOGGER = "ghsci.orchestration.resolver.apply_resolution"
_PARAM_FOR = {
    "profile": "profile",
    "simplify": "apply_osmnx_simplify",
    "threshold": "connection_threshold",
}


def _params(**overrides: Any) -> NetworkLoaderParams:
    base: dict[str, Any] = {
        "feature_type_id": FEATURE_TYPE_ID,
        "target_crs": TARGET_CRS,
        "builder_backend": LEGACY_FOLD_BACKEND,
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


@pytest.mark.unit
def test_the_spec_names_a_version_and_a_prune_length_or_none() -> None:
    assert LegacyFoldSpec().dangle_prune_m is None
    assert LegacyFoldSpec().version == "legacy-fold-v1"
    with pytest.raises(ValidationError):
        LegacyFoldSpec(dangle_prune_m=0)
    with pytest.raises(ValidationError):
        LegacyFoldSpec(version="legacy-fold-v2")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        LegacyFoldSpec(unknown=1)  # type: ignore[call-arg]


@pytest.mark.unit
def test_the_fold_with_nothing_else_set_is_valid() -> None:
    assert _params(legacy_fold={}).legacy_fold == LegacyFoldSpec()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param(
            {"component_min_nodes": 20}, "legacy network shape", id="v1-components"
        ),
        pytest.param(
            {"edge_intersection_truncation": True},
            "legacy network shape",
            id="v1-truncation",
        ),
        pytest.param(
            {"builder_backend": "columnar_v1", "component_min_nodes": 20},
            "legacy network shape",
            id="columnar-v1-components",
        ),
        # Refused by a validator older than the fold; it pins how the fold combines
        # with it, not the fold's own validator.
        pytest.param(
            {"fallback_to_legacy_on_compatibility_error": True},
            "requires builder_backend='columnar_v1'",
            id="fallback-on-the-oracle",
        ),
    ],
)
def test_the_fold_refuses_what_cannot_fold(
    overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _params(**overrides)


@pytest.mark.unit
def test_the_fold_is_built_by_either_builder_and_falls_back_only_from_columnar() -> (
    None
):
    columnar = _params(
        builder_backend="columnar_v1", fallback_to_legacy_on_compatibility_error=True
    )
    assert columnar.builder_backend == "columnar_v1"
    assert columnar.legacy_fold == LegacyFoldSpec(dangle_prune_m=15.0)
    assert _params().builder_backend == LEGACY_FOLD_BACKEND


@pytest.mark.unit
@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"profile": "walking"}, id="walking"),
        pytest.param({"profile": "cycling"}, id="cycling"),
        pytest.param({"profile": "driving"}, id="driving"),
        pytest.param({"apply_osmnx_simplify": False}, id="no-simplify"),
        pytest.param({"connection_threshold": 5}, id="threshold"),
    ],
)
def test_the_fold_takes_any_street_network_setting(overrides: dict[str, Any]) -> None:
    # Legacy's network is the fold with the defaults; other settings build another
    # network because the project asked for one.
    params = _params(**overrides)
    assert params.legacy_fold == LegacyFoldSpec(dangle_prune_m=15.0)
    assert params.model_dump(include=set(overrides)) == overrides


# ---------------------------------------------------------------------------
# Cache identity
# ---------------------------------------------------------------------------


def _key(params: NetworkLoaderParams) -> tuple[str, dict[str, Any]]:
    with mock.patch(
        "ghsci.loaders.builtins.network._installed_version",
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
def test_the_fold_is_part_of_the_cache_key_and_names_networkx_and_python() -> None:
    plain_key, plain = _key(_params(legacy_fold=None))
    key, manifest = _key(_params())
    assert key != plain_key
    assert "legacy_fold" not in plain
    # Only that one key is added: nothing else about the manifest moves.
    assert {k: v for k, v in manifest.items() if k != "legacy_fold"} == plain
    assert manifest["legacy_fold"] == {
        **_FOLD,
        "networkx_version": "pin-networkx",
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
    }


@pytest.mark.unit
def test_the_fold_on_arrays_is_its_own_cache_entry_and_osmnx_keeps_its_key() -> None:
    oracle_key, oracle = _key(_params())
    arrays_key, arrays = _key(
        _params(
            builder_backend="columnar_v1",
            fallback_to_legacy_on_compatibility_error=True,
        )
    )
    assert arrays_key != oracle_key
    # The engine names its own version, not the columnar network builder's, so a
    # change to that builder does not re-key the fold; OSMnx's entry is as it was.
    assert arrays["builder_versions"] == {
        "requested": COLUMNAR_FOLD_VERSION,
        "fallback": NETWORK_BUILDER_VERSION,
    }
    assert oracle["builder_versions"] == {"requested": NETWORK_BUILDER_VERSION}
    assert arrays["legacy_fold"] == oracle["legacy_fold"]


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
    network_builder_backend: str | None = None,
    legacy_fold_engine: Literal["auto", "oracle"] | None = None,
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
    engine = (
        {} if legacy_fold_engine is None else {"legacy_fold_engine": legacy_fold_engine}
    )
    args = resolve_apply_args(
        cfg, backend, network_builder_backend=network_builder_backend, **engine
    )
    return dict(args.params_by_role["network"])


@pytest.mark.unit
def test_a_folding_methodology_asks_for_the_fold_and_the_osmnx_builder(
    project_backend: Any,
) -> None:
    network = _network_params(project_backend)
    assert network["legacy_fold"] == _FOLD
    assert network["builder_backend"] == LEGACY_FOLD_BACKEND
    assert network["fallback_to_legacy_on_compatibility_error"] is False
    # The validated parameters accept what the resolver hands over.
    folded = NetworkLoaderParams.model_validate(network).legacy_fold
    assert folded == LegacyFoldSpec(dangle_prune_m=15.0)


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
def test_a_columnar_fallback_the_project_asked_for_is_dropped_with_the_builder(
    project_backend: Any,
) -> None:
    network = _network_params(
        project_backend,
        street_network=StreetNetworkConfig(
            fallback_to_legacy_on_compatibility_error=True
        ),
    )
    assert network["fallback_to_legacy_on_compatibility_error"] is False
    NetworkLoaderParams.model_validate(network)


@pytest.mark.unit
def test_the_array_engine_builds_the_fold_and_hands_osmnx_what_it_cannot_promise(
    project_backend: Any,
) -> None:
    network = _network_params(project_backend, legacy_fold_engine="auto")
    assert network["legacy_fold"] == _FOLD
    assert network["builder_backend"] == "columnar_v1"
    assert network["fallback_to_legacy_on_compatibility_error"] is True
    # The fold's shape is the legacy one whichever builder makes it.
    assert network["component_min_nodes"] is None
    assert network["edge_intersection_truncation"] is False
    NetworkLoaderParams.model_validate(network)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("forced", "street_network"),
    [
        pytest.param("legacy_osmnx_xml", None, id="box-wide-force"),
        pytest.param(
            None,
            StreetNetworkConfig(builder_backend="legacy_osmnx_xml"),
            id="the-project-asks",
        ),
    ],
)
def test_osmnx_is_kept_where_the_deployment_or_the_project_names_it(
    project_backend: Any,
    caplog: pytest.LogCaptureFixture,
    forced: str | None,
    street_network: StreetNetworkConfig | None,
) -> None:
    """The engine setting turns the arrays on; a builder named by the box or the
    project turns them off again, with nothing to warn about."""
    with caplog.at_level(logging.WARNING, logger="ghsci.orchestration.resolver"):
        network = _network_params(
            project_backend,
            legacy_fold_engine="auto",
            network_builder_backend=forced or "legacy_osmnx_xml",
            street_network=street_network,
        )
    assert network["builder_backend"] == LEGACY_FOLD_BACKEND
    assert network["fallback_to_legacy_on_compatibility_error"] is False
    assert not [r for r in caplog.records if r.name == _RESOLVER_LOGGER]


@pytest.mark.unit
def test_the_oracle_engine_builds_every_fold_with_osmnx_even_when_columnar_is_forced(
    project_backend: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The way back to OSMnx for the fold alone: the box-wide columnar force that
    every other project follows does not reach it, and the log says so."""
    with caplog.at_level(logging.WARNING, logger="ghsci.orchestration.resolver"):
        network = _network_params(
            project_backend,
            network_builder_backend="columnar_v1",
            legacy_fold_engine="oracle",
            street_network=StreetNetworkConfig(builder_backend="legacy_osmnx_xml"),
        )
    assert network["builder_backend"] == LEGACY_FOLD_BACKEND
    assert network["fallback_to_legacy_on_compatibility_error"] is False
    assert any("forced columnar_v1" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
def test_the_default_engine_is_the_oracle(project_backend: Any) -> None:
    """Until the arrays are certified and switched on, a fold is built as it was."""
    assert _network_params(project_backend) == _network_params(
        project_backend, legacy_fold_engine="oracle"
    )
    assert DeploymentConfig().executor.legacy_fold_engine == "oracle"


@pytest.mark.unit
@pytest.mark.parametrize("forced", [None, "columnar_v1", "legacy_osmnx_xml"])
def test_the_default_builder_and_a_matching_force_say_nothing(
    project_backend: Any, caplog: pytest.LogCaptureFixture, forced: str | None
) -> None:
    """The workflow passes the configured builder through even when nothing forces
    it, so the default columnar value is not a deployment decision to warn about."""
    configured = StreetNetworkConfig(
        builder_backend=forced if forced is not None else "columnar_v1"
    )
    with caplog.at_level(logging.WARNING, logger="ghsci.orchestration.resolver"):
        network = _network_params(
            project_backend, network_builder_backend=forced, street_network=configured
        )
    assert network["builder_backend"] == LEGACY_FOLD_BACKEND
    assert not [r for r in caplog.records if r.name == _RESOLVER_LOGGER]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("street_network", "named"),
    [
        pytest.param(StreetNetworkConfig(profile="walking"), "profile", id="profile"),
        pytest.param(StreetNetworkConfig(simplify=False), "simplify", id="simplify"),
        pytest.param(
            StreetNetworkConfig(connection_threshold=5), "threshold", id="threshold"
        ),
    ],
)
def test_the_projects_street_network_settings_reach_the_fold(
    project_backend: Any, street_network: StreetNetworkConfig, named: str
) -> None:
    network = _network_params(project_backend, street_network=street_network)
    assert network["legacy_fold"] == _FOLD
    assert network["builder_backend"] == LEGACY_FOLD_BACKEND
    expected = {
        "profile": street_network.profile,
        "simplify": street_network.simplify,
        "threshold": street_network.connection_threshold,
    }[named]
    assert network[_PARAM_FOR[named]] == expected
    # The loader takes what the resolver hands over.
    NetworkLoaderParams.model_validate(network)
