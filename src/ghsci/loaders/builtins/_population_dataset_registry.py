"""Certified population-raster semantics for canonical allocation.

Grid identity and dataset identity are deliberately separate.  A grid describes
geometry; a dataset certification describes what raster values mean.  Canonical
Phase 2 accepts extensive population counts only, so no filename, unit string, or
provider name is ever used to guess aggregation semantics.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

ValueSemantics = Literal["count", "density"]
CertificationKind = Literal["builtin", "operator_declared"]


@dataclass(frozen=True)
class PopulationDatasetCertification:
    dataset_id: str
    provider: str
    product: str
    release: str
    value_semantics: ValueSemantics
    unit: str
    nodata_policy: Literal["zero", "error", "missing"]
    title: str
    attribution: str
    license: str
    certification_kind: CertificationKind = "builtin"
    allowed_bands: tuple[int, ...] = (1,)
    expected_crs: str | None = None
    expected_resolution: tuple[float, float] | None = None


_REGISTRY: dict[str, PopulationDatasetCertification] = {
    "ghs_pop_2023a": PopulationDatasetCertification(
        dataset_id="ghs_pop_2023a",
        provider="European Commission JRC",
        product="GHS-POP",
        release="R2023A",
        value_semantics="count",
        unit="people",
        nodata_policy="zero",
        title="Global Human Settlement Population (GHS-POP) 2023A",
        attribution="© European Commission JRC",
        license="CC-BY-4.0",
        expected_crs="ESRI:54009",
        expected_resolution=(100.0, 100.0),
    ),
    "ghsl_ghs_pop_r2023a": PopulationDatasetCertification(
        dataset_id="ghsl_ghs_pop_r2023a",
        provider="European Commission JRC",
        product="GHS-POP 100 m (World Mollweide)",
        release="R2023A",
        value_semantics="count",
        unit="people",
        nodata_policy="zero",
        title="GHSL GHS-POP R2023A (100 m)",
        attribution="© European Commission JRC",
        license="CC-BY-4.0",
        # Fetch-backed: `_population_fetch` hands the loader a local clip of the
        # native `..._R2023A_54009_100_...` tiles, mosaicked with no warp, so the
        # raster this certification is checked against is ESRI:54009 at 100 m by
        # contract — the same product and grid as `ghs_pop_2023a`. Measured on
        # the live tiles: exactly 100.0 m pixels.
        expected_crs="ESRI:54009",
        expected_resolution=(100.0, 100.0),
    ),
    "worldpop_r2025a": PopulationDatasetCertification(
        dataset_id="worldpop_r2025a",
        provider="WorldPop",
        product="Global High Resolution Population",
        release="R2025A",
        value_semantics="count",
        unit="people",
        nodata_policy="zero",
        title="WorldPop Global Population (R2025A, 100 m)",
        attribution="© WorldPop, University of Southampton",
        license="CC-BY-4.0",
        # Fetch-backed: the loader always sees a local EPSG:4326 clip
        # (`_population_fetch` window-clips the per-country raster without
        # reprojecting).
        #
        # `expected_resolution` stays unset: the preset calls this product
        # "100 m", but it arrives in EPSG:4326, where the pixel pitch is in
        # degrees, and the check is `math.isclose(rel_tol=1e-9)` against the pitch
        # stored in the file. Nothing in this repo states whether that is exactly
        # 1/1200 or a rounded decimal, so any value here would be imported from
        # outside and would reject every valid raster if wrong.
        expected_crs="EPSG:4326",
    ),
}

_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def get_population_dataset(dataset_id: str) -> PopulationDatasetCertification:
    """Return a built-in certification, or validate an operator declaration."""
    try:
        return _REGISTRY[dataset_id]
    except KeyError:
        declared_digest = dataset_id.removeprefix("custom:")
        if dataset_id.startswith("custom:") and _SHA256_RE.fullmatch(declared_digest):
            return PopulationDatasetCertification(
                dataset_id=dataset_id,
                provider="custom",
                product="operator-supplied population raster",
                release="operator-declared",
                value_semantics="count",
                unit="people",
                nodata_policy="error",
                title="Operator-supplied population raster",
                attribution="operator-declared",
                license="operator-declared",
                certification_kind="operator_declared",
            )
        raise KeyError(
            f"Unknown population dataset {dataset_id!r}. Registered datasets: "
            f"{sorted(_REGISTRY)}; custom datasets must use "
            "'custom:<lowercase-64-character-sha256>'."
        ) from None


__all__ = [
    "PopulationDatasetCertification",
    "ValueSemantics",
    "get_population_dataset",
]
