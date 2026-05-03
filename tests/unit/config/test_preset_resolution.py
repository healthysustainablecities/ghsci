"""Tier 2 — ``resolve_source_selection`` merges preset defaults with overrides."""

from __future__ import annotations

import pytest

from ghsci.catalog import (
    UnknownLoaderError,
    UnknownPresetError,
    preset_registry,
    resolve_source_selection,
)
from ghsci.settings import DatasetMetadata, SourceSelection


@pytest.mark.unit
def test_preset_provides_defaults_when_user_overrides_nothing() -> None:
    sel = SourceSelection(loader="ghs_pop_loader", preset="ghs_pop_2023a")
    resolved = resolve_source_selection(sel)
    assert resolved.params == {"resolution_m": 100, "year": 2020}
    assert resolved.metadata.title.startswith("Global Human Settlement Population")


@pytest.mark.unit
def test_user_params_override_preset_defaults() -> None:
    sel = SourceSelection(
        loader="ghs_pop_loader",
        preset="ghs_pop_2023a",
        params={"year": 2025, "downsample_to_m": 250},
    )
    resolved = resolve_source_selection(sel)
    # user wins on the conflict; preset default flows through for others;
    # user's new key joins the merged dict.
    assert resolved.params == {
        "resolution_m": 100,
        "year": 2025,
        "downsample_to_m": 250,
    }


@pytest.mark.unit
def test_user_metadata_fields_override_preset_metadata_field_by_field() -> None:
    sel = SourceSelection(
        loader="ghs_pop_loader",
        preset="ghs_pop_2023a",
        metadata=DatasetMetadata(notes="Local-context override for 2024 reporting."),
    )
    resolved = resolve_source_selection(sel)
    # untouched preset fields still flow through
    assert resolved.metadata.license == "CC-BY-4.0"
    # explicit user field wins
    assert resolved.metadata.notes == "Local-context override for 2024 reporting."


@pytest.mark.unit
def test_unknown_preset_raises() -> None:
    sel = SourceSelection(loader="ghs_pop_loader", preset="not_a_real_preset")
    with pytest.raises(UnknownPresetError):
        resolve_source_selection(sel)


@pytest.mark.unit
def test_unknown_loader_raises() -> None:
    sel = SourceSelection(
        loader="no_such_loader",
        preset=None,
        metadata=DatasetMetadata(
            title="x",
            attribution="x",
            license="x",
            citations=["x"],
        ),
    )
    with pytest.raises(UnknownLoaderError):
        resolve_source_selection(sel)


@pytest.mark.unit
def test_preset_loader_mismatch_rejected() -> None:
    # ghs_pop_2023a targets ghs_pop_loader; pointing it at osm_loader is
    # a configuration bug we want surfaced loudly.
    sel = SourceSelection(loader="osm_loader", preset="ghs_pop_2023a")
    with pytest.raises(ValueError, match="targets loader"):
        resolve_source_selection(sel)


@pytest.mark.unit
def test_preset_registry_filterable_by_loader() -> None:
    pop = preset_registry.list(loader="ghs_pop_loader")
    assert [p.id for p in pop] == ["ghs_pop_2023a"]
