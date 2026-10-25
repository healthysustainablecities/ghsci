"""Certified population-raster semantics for canonical allocation.

Grid identity and dataset identity are deliberately separate.  A grid describes
geometry; a dataset certification describes what raster values mean.  Canonical
Phase 2 accepts extensive population counts only, so no filename, unit string, or
provider name is ever used to guess aggregation semantics.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Literal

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
    #: How to cite the dataset, with its DOI (DataCite's record). Recorded on every
    #: run certified as it, so a result can be traced to the product it was read
    #: from; ``None`` for an operator-declared raster, which names no publisher.
    citation: str | None = None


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
        citation=(
            "Schiavina M., Freire S., MacManus K. (2023): GHS-POP R2023A - "
            "GHS population grid multitemporal (1975-2030). European "
            "Commission, Joint Research Centre (JRC). "
            "doi:10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"
        ),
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
        citation=(
            "Schiavina M., Freire S., MacManus K. (2023): GHS-POP R2023A - "
            "GHS population grid multitemporal (1975-2030). European "
            "Commission, Joint Research Centre (JRC). "
            "doi:10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"
        ),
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
        # The pitch stored in every R2025A national file is the rounded decimal
        # 0.00083333333 (measured on ESP, MLT, LIE, MUS, SGP and ISL), not exactly
        # 1/1200 (3 arc-seconds). The check is `math.isclose` with a 1e-9 degree
        # absolute tolerance, which also admits the UN-adjusted files below.
        expected_crs="EPSG:4326",
        expected_resolution=(0.00083333333, 0.00083333333),
        citation=(
            "Bondarenko M., Priyatikanto R., Tejedor Garavito N., Zhang W., "
            "McKeen T., Cunningham A., Woods T., Hilton J., Cihan D., "
            "Nosatiuk B., Brinkhoff T., Tatem A., Sorichetta A. (2025): "
            "Constrained estimates of 2015-2030 total number of people per "
            "grid square at a resolution of 3 arc (approximately 100m at the "
            "equator) R2025A version v1. University of Southampton. "
            "doi:10.5258/SOTON/WP00839"
        ),
    ),
    # The fetch's "unconstrained" variant: a different release of the product, not a
    # variant of R2025A, so it is certified and cited as what it is.
    "worldpop_unadj_2000_2020": PopulationDatasetCertification(
        dataset_id="worldpop_unadj_2000_2020",
        provider="WorldPop",
        product="Global Project Population Counts, UN-adjusted (unconstrained)",
        release="2000-2020",
        value_semantics="count",
        unit="people",
        nodata_policy="zero",
        title="WorldPop Global Population (2000-2020, UN-adjusted, 100 m)",
        attribution="© WorldPop, University of Southampton",
        license="CC-BY-4.0",
        # Each file stores its own rounding of 3 arc-seconds (0.000833333329...
        # 0.000833333331..., measured on MLT, MUS, SGP, LIE, SMR, AND, LUX, CHE,
        # BEL), all within the 1e-9 degree tolerance of this value.
        expected_crs="EPSG:4326",
        expected_resolution=(0.00083333333, 0.00083333333),
        citation=(
            "WorldPop (2018): Global 100m Population. University of "
            "Southampton. doi:10.5258/SOTON/WP00645"
        ),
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


def population_certification(details: dict[str, Any]) -> dict[str, Any]:
    """The citation block of the dataset an ingestion run was certified as, from
    its ``details_json``; empty when it was certified as none.

    The canonical allocation manifest carries it (next to its audit, and the grid
    refused a raster that did not match). Every other grid method reads any raster, so
    it records which dataset it was told it read in ``population_source`` and whether
    that was PROVEN (the fetch built the raster from it, or it was checked against the
    dataset's CRS and pixel size): a census raster uploaded under the GHS-POP preset is
    not cited as GHS-POP."""
    manifest = details.get("allocation_manifest")
    certification = (
        manifest.get("certification") if isinstance(manifest, dict) else None
    )
    if isinstance(certification, dict):
        return certification
    source = details.get("population_source")
    if not isinstance(source, dict) or source.get("certified") is not True:
        return {}
    dataset_id = source.get("dataset_id")
    if isinstance(dataset_id, str):
        try:
            return asdict(get_population_dataset(dataset_id))
        except (KeyError, ValueError):  # unknown id, or a malformed custom one
            return {}
    return {}


__all__ = [
    "PopulationDatasetCertification",
    "ValueSemantics",
    "get_population_dataset",
    "population_certification",
]
