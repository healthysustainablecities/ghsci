"""Urban heat's own inputs are pinned, one part per file: the GRDI copy, the climate
zone map and WorldPop's age structure. The season and its scenes are the hot-season
layers' pins, and reach heat as their upstream identity."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from ghsci._hashing import tagged_digest
from ghsci.loaders.builtins import _age_structure
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
from ghsci.loaders.pins import SourcePinUnavailable
from ghsci.loaders.types import ResolvedSource
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return s2.heat_setup(tmp_path, monkeypatch)


def _params(tmp_path: Path, setup: dict[str, Any]) -> dict[str, Any]:
    return UrbanHeatLoader.resolve_runtime_params(
        {"year": 2025, "fetch_cache_dir": str(tmp_path / "cache")},
        {"region": setup["upstreams"]["region"]},
    )


def _resolve(
    params: dict[str, Any],
    pinned: dict[str, ResolvedSource] | None = None,
    mode: str = "use_available",
) -> dict[str, ResolvedSource]:
    return UrbanHeatLoader.resolve_source_with_context(
        params,
        cache_catalog_path=None,
        cache_enabled=True,
        source_update_mode=mode,  # type: ignore[arg-type]
        pinned=pinned or {},
    )


def test_urban_heat_inputs_are_pinned_per_file(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(tmp_path, setup)
    selectors = UrbanHeatLoader.source_selector(params)
    assert set(selectors) == {"grdi", "lcz", "age_structure"}
    first = _resolve(params)
    assert {part: s.source_key for part, s in first.items()} == selectors
    # no GRDI copy on this deployment: that absence is what is pinned
    assert first["grdi"].identity_sha256 == tagged_digest("grdi_absent", 2025)
    assert first["age_structure"].metadata["countries"] == ["ITA"]

    # a rerun reads what is pinned, and downloads nothing again
    asked = len(setup["urls"])
    assert _resolve(params, first) == first
    assert len(setup["urls"]) == asked

    # another year asks for other files: a new selector, so the pin does not apply
    other = UrbanHeatLoader.source_selector(params | {"year": 2024})
    assert other["age_structure"] != selectors["age_structure"]

    # WorldPop serves other bytes once the kept copy is gone: refused by name
    shutil.rmtree(tmp_path / "cache" / "worldpop_age_structure")
    download = _age_structure._download_worldpop_member

    def republished(url: str, dest: Path, *, timeout_s: float) -> None:
        download(url, dest, timeout_s=timeout_s)
        with dest.open("ab") as file:
            file.write(b"\0")

    monkeypatch.setattr(_age_structure, "_download_worldpop_member", republished)
    with pytest.raises(SourcePinUnavailable) as raised:
        _resolve(params, first)
    assert raised.value.dataset == "WorldPop R2025A age structure"
    # the update check moves to them
    moved = _resolve(params, mode="check_for_updates")
    assert moved["age_structure"].identity_sha256 != (
        first["age_structure"].identity_sha256
    )


def test_grdi_added_later_waits_for_an_update_check(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    params = _params(tmp_path, setup)
    absent = _resolve(params)
    s2.grdi_copy(tmp_path, monkeypatch)
    # pinned: the project keeps reading without GRDI
    assert _resolve(params, absent)["grdi"] == absent["grdi"]
    # unpinned (an update check): the copy is seen, by its files' SHA-256
    present = _resolve(params, mode="check_for_updates")["grdi"]
    assert present.identity_sha256 != absent["grdi"].identity_sha256
    assert present.metadata["missing_files"] == []

    # a pinned copy that leaves the deployment fails by name
    shutil.rmtree(tmp_path / "reference" / "grdi")
    with pytest.raises(SourcePinUnavailable) as raised:
        _resolve(params, {**absent, "grdi": present})
    assert raised.value.dataset == "GRDI v1"


def test_the_layers_written_follow_the_pinned_grdi(
    tmp_path: Path, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy put there later writes nothing until the pin moves."""
    absent = _resolve(_params(tmp_path, setup))
    s2.grdi_copy(tmp_path, monkeypatch)
    batch = s2.run_heat(
        tmp_path,
        setup["upstreams"],
        update={"resolved_sources": absent},
        age_countries=["ITA"],
        season="fixed",
        scale_m=200.0,
        metric_crs=s2.CRS,
    )
    assert not {"shdi", "imr"} & set(batch.details_json["keys_written"])
