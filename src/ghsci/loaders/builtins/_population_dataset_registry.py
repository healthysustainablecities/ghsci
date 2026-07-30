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
        product="GHS-POP 3 arc-second",
        release="R2023A",
        value_semantics="count",
        unit="people",
        nodata_policy="zero",
        title="GHSL GHS-POP R2023A (3 arc-second)",
        attribution="© European Commission JRC",
        license="CC-BY-4.0",
        # Fetch-backed: `_population_fetch` ALWAYS hands the loader a local
        # EPSG:4326 GeoTIFF clipped to the AOI, and the GHSL tiles it mosaics are
        # `..._R2023A_4326_3ss_...` — already 4326, merged with no warp. So the
        # raster this certification is checked against is 4326 by contract, not
        # by coincidence.
        #
        # `expected_resolution` stays unset: the product is 3 arc-second, but the
        # check is `math.isclose(rel_tol=1e-9)` against the pixel size stored in
        # the file, and whether that is exactly 1/1200 or a rounded decimal is not
        # established anywhere in this repo and there is no 4326 fixture to
        # measure. A too-strict value here rejects every real ingest, which is
        # worse than the gap it closes.
        expected_crs="EPSG:4326",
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
        # Same contract as the GHSL entry: fetch-backed, so the loader always sees
        # a local EPSG:4326 clip (`_population_fetch` window-clips the per-country
        # raster without reprojecting).
        #
        # `expected_resolution` stays unset for a second reason on top of the GHSL
        # one: the preset calls this product "100 m", but it arrives in EPSG:4326,
        # where the pixel pitch is in degrees. Nothing in this repo states what
        # that pitch is, so any value here would be imported from outside and
        # would reject valid rasters if wrong.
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
