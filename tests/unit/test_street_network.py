"""Tier 2 — typed street-network config + travel-mode profile registry.

Covers the slice-1 surface: the declarative profile registry (walking parity),
``StreetNetworkConfig`` validation + YAML round-trip, the apply-time
walking-only gate, and that ``NetworkLoader`` resolves a non-walking profile to
the right pyrosm network_type (no hardcoded walking).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
from pydantic import ValidationError

from ghsci.loaders.builtins.network import NetworkLoader, NetworkLoaderParams
from ghsci.loaders.builtins.network_profiles import (
    NETWORK_PROFILES,
    resolve_profile,
)
from ghsci.orchestration import validate_static_apply_config
from ghsci.settings import StreetNetworkConfig
from ghsci.settings.serialization import (
    project_config_from_yaml,
    project_config_to_yaml,
)
from ghsci.settings.street_network import NetworkProfile
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.testing import make_project_config

# --- profile registry -------------------------------------------------------


@pytest.mark.unit
def test_registry_keys_match_the_profile_literal() -> None:
    from typing import get_args

    assert set(NETWORK_PROFILES) == set(get_args(NetworkProfile))


@pytest.mark.unit
def test_resolve_profile_raises_on_unknown() -> None:
    with pytest.raises(ValueError, match="unknown street-network profile"):
        resolve_profile("flying")


@pytest.mark.unit
def test_walking_profile_reproduces_legacy_defaults() -> None:
    """Walking must be byte-identical to today: pyrosm built-in filter
    (edge_excludes=None) + the Boeing & Higgs overpass regex."""
    walking = NETWORK_PROFILES["walking"]
    assert walking.pyrosm_network_type == "walking"
    assert walking.osmnx_network_type == "walk"
    assert walking.edge_excludes is None  # pyrosm built-in
    assert walking.overpass_filter is not None
    assert '["foot"!~"no"]' in walking.overpass_filter  # the legacy regex
    # cycling/driving lean on osmnx/pyrosm built-ins (no custom overpass filter).
    assert NETWORK_PROFILES["cycling"].overpass_filter is None
    assert NETWORK_PROFILES["driving"].overpass_filter is None
    assert NETWORK_PROFILES["cycling"].pyrosm_network_type == "cycling"
    assert NETWORK_PROFILES["driving"].pyrosm_network_type == "driving"


# --- StreetNetworkConfig ----------------------------------------------------


@pytest.mark.unit
def test_config_defaults_are_walking_overpass() -> None:
    sn = StreetNetworkConfig()
    assert sn.profile == "walking"
    assert sn.reader == "overpass"
    # Industry-standard routable graph: simplify on by default.
    assert sn.simplify is True


@pytest.mark.unit
def test_config_rejects_removed_legacy_keys() -> None:
    """``extra="forbid"`` rejects the old override-style keys, so a stale
    config fails loud rather than silently ignoring them. ``intersection_tolerance_m``
    is now one of them — the destructive consolidation path was removed."""
    for bad in ("network_type", "network_overrides", "target_crs"):
        with pytest.raises(ValidationError):
            StreetNetworkConfig(**{bad: "walking"})


@pytest.mark.unit
def test_config_rejects_removed_intersection_tolerance_key() -> None:
    # The routing-graph consolidation knob was removed; a stale config that
    # still sets it must fail loud, not silently ignore it.
    with pytest.raises(ValidationError):
        StreetNetworkConfig(intersection_tolerance_m=10.0)


@pytest.mark.unit
def test_project_config_yaml_round_trip_with_street_network() -> None:
    cfg = make_project_config(
        street_network=StreetNetworkConfig(simplify=True, retain_all=True)
    )
    text = project_config_to_yaml(cfg)
    assert "street_network:" in text
    back = project_config_from_yaml(text)
    assert back.street_network.simplify is True
    assert back.street_network.retain_all is True
    assert back.street_network.profile == "walking"


@pytest.mark.unit
def test_origin_model_defaults_to_street_sample_points() -> None:
    assert StreetNetworkConfig().origin_model == "street_sample_points"


@pytest.mark.unit
def test_origin_model_rejects_unknown_value() -> None:
    with pytest.raises(ValidationError):
        StreetNetworkConfig(origin_model="hexagon")


@pytest.mark.unit
def test_origin_model_round_trips_through_yaml() -> None:
    cfg = make_project_config(street_network=StreetNetworkConfig(origin_model="grid"))
    back = project_config_from_yaml(project_config_to_yaml(cfg))
    assert back.street_network.origin_model == "grid"


# --- apply-time walking gate ------------------------------------------------


@pytest.mark.unit
def test_apply_gate_accepts_walking() -> None:
    cfg = make_project_config(street_network=StreetNetworkConfig(profile="walking"))
    # Should not raise on the profile check (region/sources are factory-valid).
    validate_static_apply_config(cfg)


@pytest.mark.unit
@pytest.mark.parametrize("profile", ["cycling", "driving"])
def test_apply_accepts_non_walking_profiles(profile: str) -> None:
    """Slice 2a lifted the walking-only gate: cycling/driving now apply, with
    results stamped by the travel-mode dimension so they coexist with walking."""
    cfg = make_project_config(street_network=StreetNetworkConfig(profile=profile))
    validate_static_apply_config(cfg)  # no raise


@pytest.mark.unit
def test_apply_gate_rejects_geographic_metric_crs() -> None:
    """The network's ``target_crs`` is the project ``metric_crs``; a geographic
    CRS would project the graph in degrees and break metric consolidation +
    buffering. Apply must reject it."""
    from ghsci.settings import CRSReference

    cfg = make_project_config(metric_crs=CRSReference(id="EPSG:4326"))
    with pytest.raises(UnresolvableConfigError, match="projected \\(metric\\) CRS"):
        validate_static_apply_config(cfg)


@pytest.mark.unit
def test_apply_gate_accepts_projected_metric_crs() -> None:
    from ghsci.settings import CRSReference

    cfg = make_project_config(metric_crs=CRSReference(id="EPSG:32628"))
    validate_static_apply_config(cfg)  # UTM 28N — projected, no raise


# --- NetworkLoader profile wiring (no hardcoded walking) ---------------------


@pytest.mark.unit
def test_loader_resolves_profile_to_pyrosm_network_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``profile="cycling"`` must reach pyrosm as ``network_type="cycling"`` —
    proving the profile→registry→reader wiring and that no walking constant is
    hardcoded in the build path."""
    captured: dict[str, Any] = {}

    class _Stop(Exception):
        pass

    def _fake_read(
        self: NetworkLoader,
        *,
        pbf_path: Path,
        region_polygon: Any,
        pyrosm_network_type: str,
        edge_excludes: list[str] | None = None,
    ) -> tuple[Any, Any]:
        captured["network_type"] = pyrosm_network_type
        captured["edge_excludes"] = edge_excludes
        raise _Stop()

    monkeypatch.setattr(NetworkLoader, "_read_pbf_to_gdfs", _fake_read)

    params = NetworkLoaderParams(
        feature_type_id=str(uuid4()),
        profile="cycling",
        pbf_reader="pyrosm",
        target_crs="EPSG:3857",
    )
    with pytest.raises(_Stop):
        NetworkLoader()._build_graph(
            pbf_path=Path("x.pbf"),
            region_polygon=sg.box(0.0, 0.0, 1.0, 1.0),
            params=params,
            target_crs="EPSG:3857",
        )

    assert captured["network_type"] == "cycling"
    assert captured["edge_excludes"] is None  # cycling profile default
