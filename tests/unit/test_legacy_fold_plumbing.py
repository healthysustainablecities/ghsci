"""Tier 2 — the plumbing that asks the network loader for legacy GHSCI's build.

Legacy folds a directed OSMnx read into an undirected graph and drops short dead
ends (``_03``). ``legacy_fold`` on the network loader's parameters is the request;
the methodology policy (``network_construction``, ``network_dangle_prune_fraction``)
is the source; the resolver turns one into the other and picks the only builder that
can do it. No shipped policy row asks for it yet, so these tests drive the resolver
with a test-only row. Everything is inert for a project that does not ask: its
parameter dump, cache key and resolver output are pinned by
``test_network_identity_pins.py``.
"""

from __future__ import annotations

import dataclasses
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import uuid4

import pytest
import shapely.geometry as sg
from pydantic import ValidationError

from ghsci.indicators import methodology
from ghsci.loaders.builtins.network import (
    LEGACY_FOLD_BACKEND,
    LegacyFoldSpec,
    NetworkLoader,
    NetworkLoaderParams,
    _network_artifact_key,
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.orchestration import resolve_apply_args
from ghsci.settings import SamplePointsConfig, StreetNetworkConfig
from ghsci.storage.errors import UnresolvableConfigError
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
            {"builder_backend": "columnar_v1"},
            "builder_backend='legacy_osmnx_xml'",
            id="columnar-builder",
        ),
        pytest.param(
            {"profile": "walking"}, "profile='ghsci_pedestrian'", id="walking"
        ),
        pytest.param(
            {"profile": "cycling"}, "profile='ghsci_pedestrian'", id="cycling"
        ),
        pytest.param(
            {"profile": "driving"}, "profile='ghsci_pedestrian'", id="driving"
        ),
        pytest.param(
            {"apply_osmnx_simplify": False},
            "apply_osmnx_simplify=True",
            id="no-simplify",
        ),
        pytest.param(
            {"connection_threshold": 5}, "connection_threshold=None", id="threshold"
        ),
        # The last three are refused by validators older than the fold; they pin how
        # the fold combines with them, not the fold's own validator.
        pytest.param(
            {"component_min_nodes": 20}, "v1 network shape", id="v1-components"
        ),
        pytest.param(
            {"edge_intersection_truncation": True},
            "v1 network shape",
            id="v1-truncation",
        ),
        pytest.param(
            {"fallback_to_legacy_on_compatibility_error": True},
            "requires builder_backend='columnar_v1'",
            id="fallback",
        ),
    ],
)
def test_the_fold_refuses_what_legacy_did_not_build(
    overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        _params(**overrides)


@pytest.mark.unit
def test_the_fold_names_every_conflict_at_once() -> None:
    with pytest.raises(ValidationError) as caught:
        _params(
            builder_backend="columnar_v1", profile="walking", connection_threshold=3
        )
    text = str(caught.value)
    assert "builder_backend" in text
    assert "profile" in text
    assert "connection_threshold" in text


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
def test_each_prune_length_and_the_unpruned_fold_are_different_networks() -> None:
    keys = {
        _key(_params(legacy_fold={"dangle_prune_m": length}))[0]
        for length in (None, 15.0, 20.0)
    }
    assert len(keys) == 3


# ---------------------------------------------------------------------------
# The loader does not build it yet
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_the_loader_refuses_the_fold_until_it_can_build_it(tmp_path: Path) -> None:
    from tests.unit.test_region_loader_unit import _make_ctx

    ctx = _make_ctx(_params().model_dump(mode="json"), tmp_path)
    with pytest.raises(NotImplementedError, match="legacy_fold"):
        NetworkLoader().derive(ctx, upstreams={})


# ---------------------------------------------------------------------------
# The resolver
# ---------------------------------------------------------------------------


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[Any]:
    with duckdb_backend(tmp_path) as db:
        yield db.open_project_backend(ProjectId(uuid4()))


@pytest.fixture
def folding_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """``legacy_v4_16`` as it will read once its network rule is flipped."""
    shipped = methodology._POLICIES["legacy_v4_16"]
    monkeypatch.setitem(
        methodology._POLICIES,
        "legacy_v4_16",
        dataclasses.replace(
            shipped,
            network_construction="legacy_directed_fold",
            network_dangle_prune_fraction=0.5,
        ),
    )


def _network_params(
    backend: Any,
    *,
    network_builder_backend: str | None = None,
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
    args = resolve_apply_args(
        cfg, backend, network_builder_backend=network_builder_backend
    )
    return dict(args.params_by_role["network"])


@pytest.mark.unit
@pytest.mark.usefixtures("folding_policy")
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
@pytest.mark.usefixtures("folding_policy")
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
        dataclasses.replace(shipped, network_construction="legacy_directed_fold"),
    )
    assert _network_params(project_backend)["legacy_fold"]["dangle_prune_m"] is None


@pytest.mark.unit
@pytest.mark.usefixtures("folding_policy")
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
@pytest.mark.usefixtures("folding_policy")
def test_a_deployment_forcing_the_columnar_builder_loses_to_the_methodology(
    project_backend: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The project asks for the OSMnx builder and the deployment forces columnar:
    the methodology still wins, and the log says whose setting lost."""
    with caplog.at_level(logging.WARNING, logger="ghsci.orchestration.resolver"):
        network = _network_params(
            project_backend,
            network_builder_backend="columnar_v1",
            street_network=StreetNetworkConfig(builder_backend="legacy_osmnx_xml"),
        )
    assert network["builder_backend"] == LEGACY_FOLD_BACKEND
    assert any("forced columnar_v1" in r.getMessage() for r in caplog.records)


@pytest.mark.unit
@pytest.mark.usefixtures("folding_policy")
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
@pytest.mark.usefixtures("folding_policy")
@pytest.mark.parametrize(
    ("street_network", "named"),
    [
        pytest.param(StreetNetworkConfig(profile="walking"), "profile", id="profile"),
        pytest.param(StreetNetworkConfig(simplify=False), "simplify", id="simplify"),
        pytest.param(
            StreetNetworkConfig(connection_threshold=5),
            "connection_threshold",
            id="threshold",
        ),
    ],
)
def test_settings_the_fold_cannot_honour_are_refused_in_the_projects_terms(
    project_backend: Any, street_network: StreetNetworkConfig, named: str
) -> None:
    with pytest.raises(UnresolvableConfigError, match=named) as caught:
        _network_params(project_backend, street_network=street_network)
    assert "legacy_v4_16" in str(caught.value)
