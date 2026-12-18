"""Tier 2 — ``package://`` bundled-asset locator resolution.

The locator is the stable form configs store instead of a release-local
absolute path (which changes every deploy and churned the example's freshness
fingerprint — false "results are out of date" after every merge to main).
Resolution is a trust boundary: config-supplied text must only ever resolve to
the exact allowlisted example assets.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.bundled_data import (
    LAS_PALMAS_POP_TIF,
    PACKAGE_LOCATOR_PREFIX,
    bundled_data_locator,
    example_asset_paths,
    is_package_locator,
    resolve_source_locator,
)


@pytest.mark.unit
def test_locator_resolves_to_allowlisted_file() -> None:
    locator = bundled_data_locator(LAS_PALMAS_POP_TIF)
    assert locator == f"{PACKAGE_LOCATOR_PREFIX}{LAS_PALMAS_POP_TIF}"
    resolved = resolve_source_locator(locator)
    assert isinstance(resolved, str)
    assert Path(resolved).resolve() in example_asset_paths()


@pytest.mark.unit
def test_non_locator_values_pass_through_unchanged() -> None:
    for value in ("/uploads/user.tif", "relative.zip", None, 7, Path("/x")):
        assert resolve_source_locator(value) is value
    assert not is_package_locator("/uploads/user.tif")


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad",
    [
        f"{PACKAGE_LOCATOR_PREFIX}../../etc/passwd",
        f"{PACKAGE_LOCATOR_PREFIX}nope.tif",
        f"{PACKAGE_LOCATOR_PREFIX}",
        # a shipped file outside the example's input set is NOT locator-addressable
        f"{PACKAGE_LOCATOR_PREFIX}country_boundaries_ne_10m.parquet",
    ],
)
def test_malformed_or_unlisted_locator_errors_instead_of_passthrough(
    bad: str,
) -> None:
    # Erroring beats passthrough: a literal ``package://`` string reaching
    # fiona/rasterio would fail far away with a baffling message.
    with pytest.raises(ValueError, match="bundled-asset locator"):
        resolve_source_locator(bad)


@pytest.mark.unit
def test_locator_factory_rejects_non_allowlisted_names() -> None:
    with pytest.raises(ValueError):
        bundled_data_locator("country_boundaries_ne_10m.parquet")


@pytest.mark.unit
def test_a_pinned_locator_resolves_only_to_the_bytes_it_names() -> None:
    """``<name>@sha256:<digest>`` resolves like the bare locator when the
    shipped file has that digest, and refuses it otherwise: an install whose
    package data changed must not run a pinned example on other bytes."""
    from ghsci._hashing import sha256_file
    from ghsci.bundled_data import LAS_PALMAS_2025_OSM_PBF, pinned_bundled_data_locator

    pinned = pinned_bundled_data_locator(LAS_PALMAS_2025_OSM_PBF)
    bare = bundled_data_locator(LAS_PALMAS_2025_OSM_PBF)
    digest = pinned.removeprefix(f"{bare}@sha256:")
    assert digest != pinned
    resolved = resolve_source_locator(pinned)
    assert resolved == resolve_source_locator(bare)
    assert sha256_file(str(resolved)) == digest

    with pytest.raises(ValueError, match="sha256"):
        resolve_source_locator(f"{bare}@sha256:{'0' * 64}")
    with pytest.raises(ValueError, match="bundled-asset locator"):
        resolve_source_locator(f"{bare}@sha256:not-a-digest")
