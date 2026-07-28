"""Tier 2 — typed street-network config + travel-mode profile registry.

Covers the slice-1 surface: the declarative profile registry
(``ghsci_pedestrian`` legacy parity + pure built-in modes),
``StreetNetworkConfig`` validation + YAML round-trip, the apply-time profile
gate, and that ``NetworkLoader`` resolves a non-default profile to the right
pyrosm network_type (no hardcoded mode).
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


# The published GHSCI street-network definition — must stay byte-identical to
# legacy v0's ``network_analysis.pedestrian`` Overpass query (config.yml).
_LEGACY_PEDESTRIAN_FILTER = (
    '["highway"]["area"!~"yes"]'
    '["highway"!~"motor|proposed|construction|abandoned|platform|raceway"]'
    '["foot"!~"no"]["service"!~"private"]["access"!~"private"]'
)


@pytest.mark.unit
def test_ghsci_pedestrian_profile_reproduces_legacy_defaults() -> None:
    """``ghsci_pedestrian`` carries the published methodology: the exact
    Boeing & Higgs 2022 overpass regex (byte-identical to legacy v0) + the
    legacy-parity pyrosm exclude list (keeps ``cycleway``)."""
    gp = NETWORK_PROFILES["ghsci_pedestrian"]
    assert gp.pyrosm_network_type == "walking"
    assert gp.osmnx_network_type == "walk"
    assert gp.overpass_filter == _LEGACY_PEDESTRIAN_FILTER
    assert gp.edge_excludes == [
        "motor",
        "proposed",
        "construction",
        "abandoned",
        "platform",
        "raceway",
        "motorway",
        "motorway_link",
    ]
    assert "cycleway" not in gp.edge_excludes  # pedestrians walk on cycleways


@pytest.mark.unit
def test_builtin_profiles_use_pure_osmnx_pyrosm_filters() -> None:
    """walking/cycling/driving are the pure built-in modes: no custom overpass
    filter, no pyrosm exclude override."""
    for mode, pyrosm_type in (
        ("walking", "walking"),
        ("cycling", "cycling"),
        ("driving", "driving"),
    ):
        spec = NETWORK_PROFILES[mode]
        assert spec.overpass_filter is None, mode
        assert spec.edge_excludes is None, mode
        assert spec.pyrosm_network_type == pyrosm_type
    assert NETWORK_PROFILES["walking"].osmnx_network_type == "walk"
    assert NETWORK_PROFILES["cycling"].osmnx_network_type == "bike"
    assert NETWORK_PROFILES["driving"].osmnx_network_type == "drive"


# --- StreetNetworkConfig ----------------------------------------------------


@pytest.mark.unit
def test_config_defaults_are_ghsci_pedestrian_overpass() -> None:
    sn = StreetNetworkConfig()
    assert sn.profile == "ghsci_pedestrian"
    assert sn.reader == "overpass"
    # Industry-standard routable graph: simplify on by default.
    assert sn.simplify is True
    # Intersection counting consolidates at the published 12 m by default.
    assert sn.intersection_count_tolerance_m == 12.0


@pytest.mark.unit
def test_intersection_count_tolerance_accepts_null_rejects_nonpositive() -> None:
    assert (
        StreetNetworkConfig(
            intersection_count_tolerance_m=None
        ).intersection_count_tolerance_m
        is None
    )
    assert (
        StreetNetworkConfig(
            intersection_count_tolerance_m=20.0
        ).intersection_count_tolerance_m
        == 20.0
    )
    for bad in (0.0, -5.0):
        with pytest.raises(ValidationError):
            StreetNetworkConfig(intersection_count_tolerance_m=bad)


@pytest.mark.unit
def test_overpass_max_age_days_defaults_and_validation() -> None:
    sn = StreetNetworkConfig()
    assert sn.overpass_max_age_days == 30
    assert StreetNetworkConfig(overpass_max_age_days=None).overpass_max_age_days is None
    assert StreetNetworkConfig(overpass_max_age_days=90).overpass_max_age_days == 90
    for bad in (0, -7):
        with pytest.raises(ValidationError):
            StreetNetworkConfig(overpass_max_age_days=bad)


@pytest.mark.unit
def test_overpass_cache_window_quantizes_to_epoch_anchored_windows() -> None:
    """The freshness token is the ISO start date of the epoch-anchored window:
    stable within a window (same idempotency key), rolls at the boundary."""
    from datetime import date, timedelta

    from ghsci.orchestration.resolver.apply_resolution import overpass_cache_window

    # 30-day windows anchored at the epoch: days 20635..20664 share a window.
    start = date(1970, 1, 1) + timedelta(days=20640 - 20640 % 30)
    day_in_window = date(1970, 1, 1) + timedelta(days=20640)
    assert overpass_cache_window(day_in_window, 30) == start.isoformat()
    # Every day of the window maps to the same token…
    assert overpass_cache_window(start, 30) == start.isoformat()
    assert overpass_cache_window(start + timedelta(days=29), 30) == start.isoformat()
    # …and the next day rolls to a new one, exactly 30 days later.
    assert (
        overpass_cache_window(start + timedelta(days=30), 30)
        == (start + timedelta(days=30)).isoformat()
    )
    # Window width follows the policy (7-day window rolls weekly).
    assert overpass_cache_window(start, 7) != overpass_cache_window(
        start + timedelta(days=7), 7
    )


@pytest.mark.unit
def test_network_params_accept_cache_window_token() -> None:
    p = NetworkLoaderParams(feature_type_id=str(uuid4()))
    assert p.overpass_cache_window is None
    p2 = NetworkLoaderParams(
        feature_type_id=str(uuid4()), overpass_cache_window="2026-06-21"
    )
    assert p2.overpass_cache_window == "2026-06-21"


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
    assert back.street_network.profile == "ghsci_pedestrian"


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


# --- apply-time profile gate --------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "profile", ["ghsci_pedestrian", "walking", "cycling", "driving"]
)
def test_apply_accepts_every_registered_profile(profile: str) -> None:
    """Slice 2a lifted the single-mode gate: every registered profile applies,
    with results stamped by the travel-mode dimension so modes coexist."""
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


# --- NetworkLoader profile wiring (no hardcoded mode) -------------------------


class _Stop(Exception):
    """Raised by the capture stubs to halt _build_graph after the read call."""


def _capture_pyrosm_read(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """Stub ``NetworkLoader._read_pbf_to_gdfs`` to record the resolved pyrosm
    network_type + edge excludes, then raise ``_Stop``."""
    captured: dict[str, Any] = {}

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
    return captured


@pytest.mark.unit
@pytest.mark.parametrize(
    ("profile", "expected_type", "expected_excludes"),
    [
        # No mode constant hardcoded in the build path: cycling → pyrosm
        # built-in filter; ghsci_pedestrian → legacy-parity exclude list.
        ("cycling", "cycling", None),
        (
            "ghsci_pedestrian",
            "walking",
            NETWORK_PROFILES["ghsci_pedestrian"].edge_excludes,
        ),
    ],
)
def test_loader_pyrosm_resolves_profile(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    expected_type: str,
    expected_excludes: list[str] | None,
) -> None:
    captured = _capture_pyrosm_read(monkeypatch)
    params = NetworkLoaderParams(
        feature_type_id=str(uuid4()),
        profile=profile,  # type: ignore[arg-type]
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

    assert captured["network_type"] == expected_type
    assert captured["edge_excludes"] == expected_excludes


@pytest.mark.unit
def test_loader_pyrosm_empty_exclude_override_beats_profile_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit EMPTY ``edge_filter_overrides`` means "exclude nothing" and
    must reach pyrosm as ``[]`` — not silently fall back to ghsci_pedestrian's
    non-empty profile default (Codex review: falsy-``or`` trap)."""
    captured = _capture_pyrosm_read(monkeypatch)
    params = NetworkLoaderParams(
        feature_type_id=str(uuid4()),
        profile="ghsci_pedestrian",
        pbf_reader="pyrosm",
        edge_filter_overrides=[],
        target_crs="EPSG:3857",
    )
    with pytest.raises(_Stop):
        NetworkLoader()._build_graph(
            pbf_path=Path("x.pbf"),
            region_polygon=sg.box(0.0, 0.0, 1.0, 1.0),
            params=params,
            target_crs="EPSG:3857",
        )

    assert captured["edge_excludes"] == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("profile", "expected_filter", "expected_type"),
    [
        ("ghsci_pedestrian", _LEGACY_PEDESTRIAN_FILTER, "walk"),
        ("walking", None, "walk"),
        ("cycling", None, "bike"),
    ],
)
def test_loader_overpass_resolves_profile_filter(
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    expected_filter: str | None,
    expected_type: str,
) -> None:
    """The overpass reader receives the profile's custom_filter verbatim —
    ``ghsci_pedestrian`` → the exact legacy regex (replicating legacy v0's
    ``ox.graph_from_polygon(custom_filter=..., network_type='walk')``);
    walking/cycling → ``None`` → osmnx built-in filter for the mode."""
    captured: dict[str, Any] = {}

    def _fake_overpass(
        self: NetworkLoader,
        *,
        region_polygon: Any,
        osmnx_network_type: str,
        custom_filter: str | None,
        retain_all: bool,
        overpass_date: str | None,
        simplify: bool,
        osmnx_cache_dir: Any = None,
    ) -> Any:
        captured["custom_filter"] = custom_filter
        captured["network_type"] = osmnx_network_type
        raise _Stop()

    monkeypatch.setattr(NetworkLoader, "_read_overpass_to_graph", _fake_overpass)

    params = NetworkLoaderParams(
        feature_type_id=str(uuid4()),
        profile=profile,  # type: ignore[arg-type]
        pbf_reader="overpass",
        target_crs="EPSG:3857",
    )
    with pytest.raises(_Stop):
        NetworkLoader()._build_graph(
            pbf_path=None,
            region_polygon=sg.box(0.0, 0.0, 1.0, 1.0),
            params=params,
            target_crs="EPSG:3857",
        )

    assert captured["custom_filter"] == expected_filter
    assert captured["network_type"] == expected_type
