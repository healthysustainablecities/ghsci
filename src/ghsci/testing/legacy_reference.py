"""Legacy's own Earth Engine runs of the seven reference cities, and how the replica is
compared with them (ADR 0019; heat's ``legacy_open`` route).

The reference is ``tests/fixtures/legacy_ee``: legacy's run A of each city, its inputs
(region, parks) and its annual NDVI raster, with hashes in ``MANIFEST.json``. The
comparison is the parity study's protocol: ``compare_all_x.py`` for each input, sub-index
and the index, ``class5_membership.py`` for the most vulnerable class, both on the
study's frozen statistics (``ghsci.testing.parity_stats``). The live tests and the
notebooks in ``testing/`` share it.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from ghsci.imagery.legacy_heat_index import SUB_INDICES
from ghsci.testing import parity_stats as S

if TYPE_CHECKING:
    import geopandas as gpd

    from ghsci.imagery.ee_emulation import Points
    from ghsci.imagery.legacy_heat_index import Index

#: Legacy's reference runs in the source checkout; an installed package has none.
_SOURCE_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "legacy_ee"
#: Legacy's own layer and raw column per input (``compare_all_x.py``, ``TABLES``).
TABLES = {
    "lst": ("guhvi_lst", "lst"),
    "lsa": ("guhvi_lsa", "albedo"),
    "ndvi": ("guhvi_ndvi", "ndvi"),
    "ndbi": ("guhvi_ndbi", "ndbi"),
    "lcz": ("guhvi_lcz", "remapped"),
    "popd": ("guhvi_popd", "ghs_pop"),
    "popv": ("guhvi_popv", "percent_popv"),
    "cdr": ("guhvi_cdr", "child_dependency_ratio"),
    "shdi": ("guhvi_shdi", "b1"),
    "imr": ("guhvi_imr", "b1"),
}
#: The study's margins on an input's raw value, where it set them.
MARGINS_RAW = {
    "lst": {"bias_max": 0.5, "rmse_max": 1.0, "ccc_min": 0.95},
    "lsa": {"ccc_min": 0.90},
}
#: Index points either side of the cut-off into the most vulnerable class within which a
#: cell is not judged (``class5_membership.py``).
BAND = 0.5
#: Legacy's no-data value in its NDVI raster.
_NODATA = -9999


@dataclass(frozen=True)
class ReferenceCity:
    code: str
    name: str
    crs: str
    hot_season: tuple[str, str]


def reference_dir() -> Path:
    """Legacy's reference runs: ``GHSCI_LEGACY_REFERENCE_DIR``, else the checkout's."""
    return Path(os.environ.get("GHSCI_LEGACY_REFERENCE_DIR") or _SOURCE_DIR)


def _dir(given: Path | None) -> Path:
    return reference_dir() if given is None else given


@cache
def _cities(reference_dir: Path) -> dict[str, ReferenceCity]:
    manifest = json.loads((reference_dir / "MANIFEST.json").read_text())
    return {
        code: ReferenceCity(
            code=code,
            name=city["name"],
            crs=f"EPSG:{city['srid']}",
            hot_season=(city["hot_season"][0], city["hot_season"][1]),
        )
        for code, city in manifest["cities"].items()
    }


def reference_cities(given: Path | None = None) -> dict[str, ReferenceCity]:
    """The reference cities, by code, from ``MANIFEST.json``."""
    return _cities(_dir(given))


def has_reference(code: str, *, reference_dir: Path | None = None) -> bool:
    """Whether legacy's run of ``code`` is in ``reference_dir``."""
    return (_dir(reference_dir) / f"{code}_R-A.gpkg").is_file()


def reference_region(code: str, *, reference_dir: Path | None = None) -> Any:
    """Legacy's study region of ``code``, in EPSG:4326."""
    import geopandas as gpd

    frame = gpd.read_file(_dir(reference_dir) / f"{code}_inputs.gpkg", layer="region")
    return frame.to_crs(4326).geometry.union_all()


def reference_parks(
    code: str, *, reference_dir: Path | None = None
) -> gpd.GeoDataFrame:
    """Legacy's public open spaces of ``code`` (``aos_id``), in EPSG:4326."""
    import geopandas as gpd

    frame = gpd.read_file(_dir(reference_dir) / f"{code}_inputs.gpkg", layer="parks")
    return frame.to_crs(4326)


def cell_keys(x: Any, y: Any) -> list[tuple[int, int]]:
    """A 1 km cell by its centre, as the study matches cells."""
    return list(
        zip(
            np.floor(np.asarray(x) / 1000).astype(int),
            np.floor(np.asarray(y) / 1000).astype(int),
            strict=True,
        )
    )


@cache
def _layer(path: Path, layer: str, crs: str) -> gpd.GeoDataFrame:
    import geopandas as gpd

    return gpd.read_file(path, layer=layer).to_crs(crs)


def legacy_cells(
    code: str,
    layer: str,
    columns: dict[str, str],
    *,
    reference_dir: Path | None = None,
) -> pd.DataFrame:
    """A layer of legacy's own run: ``columns`` renamed, and each cell's key."""
    frame = _layer(
        _dir(reference_dir) / f"{code}_R-A.gpkg",
        layer,
        reference_cities(reference_dir)[code].crs,
    )
    centres = frame.geometry.centroid
    out = pd.DataFrame(frame[list(columns)].rename(columns=columns))
    out["cx"], out["cy"] = centres.x.to_numpy(), centres.y.to_numpy()
    out["key"] = cell_keys(out["cx"], out["cy"])
    return out


def cells_frame(cells: Points, index: Index) -> pd.DataFrame:
    """The replica's cells that touch the region, a row each."""
    touching = np.isfinite(index.cells["land"])
    out = pd.DataFrame({"key": cell_keys(cells.x[touching], cells.y[touching])})
    for key, values in index.cells.items():
        out[key] = values[touching]
    for key, values in index.scores.items():
        out[f"{key}_norm"] = values[touching]
    return out


def _matched(legacy: pd.DataFrame, ours: pd.DataFrame) -> tuple[pd.DataFrame, int, int]:
    """The cells both sides have, and how many each side has that the other lacks."""
    both = set(legacy["key"]) & set(ours["key"])
    return (
        legacy.merge(ours, on="key"),
        int((~ours["key"].isin(both)).sum()),
        int((~legacy["key"].isin(both)).sum()),
    )


def _continuous(
    merged: pd.DataFrame, ours_col: str, unmatched: tuple[int, int], **margins: Any
) -> dict[str, Any]:
    ours_values = merged[ours_col].to_numpy(float)
    theirs_values = merged["theirs"].to_numpy(float)
    counted = {"unmatched_ours": unmatched[0], "unmatched_legacy": unmatched[1]}
    if not (np.isfinite(ours_values) & np.isfinite(theirs_values)).any():
        # an input with no range has no score: nothing to compare
        return {"n": 0, "decision": "n/a", **counted}
    found: dict[str, Any] = S.continuous(
        ours_values,
        theirs_values,
        merged["cx"].to_numpy(),
        merged["cy"].to_numpy(),
        **margins,
    )
    return found | counted


def compare_heat(
    code: str, cells: Points, index: Index, *, reference_dir: Path | None = None
) -> dict[str, Any]:
    """Every outcome of the study's cell comparison (``compare_all_x.py``), and the
    membership of the most vulnerable class (``class5_membership.py``), of the
    replica's ``index`` on ``cells`` against legacy's run of ``code``. Each continuous
    outcome also counts the cells only one side has (``unmatched_ours``,
    ``unmatched_legacy``)."""
    ours = cells_frame(cells, index)
    out: dict[str, Any] = {}
    for key, (layer, raw) in TABLES.items():
        if key not in ours:
            continue
        legacy = legacy_cells(
            code,
            layer,
            {raw: "raw", "normalised_band": "norm"},
            reference_dir=reference_dir,
        )
        merged, *unmatched = _matched(legacy, ours)
        out[f"{key}_raw"] = _continuous(
            merged.rename(columns={"raw": "theirs"}),
            key,
            (unmatched[0], unmatched[1]),
            **MARGINS_RAW.get(key, {}),
        )
        out[f"{key}_norm"] = _continuous(
            merged.rename(columns={"norm": "theirs"}),
            f"{key}_norm",
            (unmatched[0], unmatched[1]),
            bias_max=3,
            ccc_min=0.90,
        )
    for key in SUB_INDICES:
        legacy = legacy_cells(
            code,
            f"guhvi_{key}",
            {"equal_weighted_average": "theirs"},
            reference_dir=reference_dir,
        )
        merged, *unmatched = _matched(legacy, ours)
        out[key] = _continuous(
            merged, key, (unmatched[0], unmatched[1]), bias_max=3, ccc_min=0.90
        )
    legacy = legacy_cells(
        code,
        "guhvi_guhvi",
        {"equal_weighted_average": "theirs", "guhvi_class": "cls"},
        reference_dir=reference_dir,
    )
    merged, *unmatched = _matched(legacy, ours)
    out["guhvi"] = _continuous(
        merged, "guhvi", (unmatched[0], unmatched[1]), bias_max=3, ccc_min=0.95
    )
    judged = merged[merged["cls"].notna() & merged["guhvi_class"].notna()]
    if judged.empty:
        # no index (a run without GRDI writes none): no class to compare
        out["guhvi_class"] = out["class5_membership"] = {"n": 0, "decision": "n/a"}
        return out
    out["guhvi_class"] = S.classes(
        merged["guhvi_class"].to_numpy(float),
        merged["cls"].to_numpy(float),
        merged["cx"].to_numpy(),
        merged["cy"].to_numpy(),
    )

    # which cells are in the most vulnerable class, outside the band at the cut-off
    low5 = float(legacy["theirs"][legacy["cls"] >= 5].min())
    high4 = float(legacy["theirs"][legacy["cls"] <= 4].max())
    in_band = ((judged["theirs"] - (high4 + low5) / 2).abs() <= BAND).to_numpy()
    kept = judged[~in_band]
    a = (kept["guhvi_class"].to_numpy() >= 5).astype(float)
    b = (kept["cls"].to_numpy() >= 5).astype(float)
    blocks = S.blocks(kept["cx"].to_numpy(), kept["cy"].to_numpy())
    kappa, jaccard = S.boot(S.kappa, blocks, a, b), S.boot(S.jaccard, blocks, a, b)
    decisions = [S.decide(kappa[1:3], lo_ok=0.85), S.decide(jaccard[1:3], lo_ok=0.85)]
    out["class5_membership"] = {
        "n": len(kept),
        "ours_only": int(((a == 1) & (b == 0)).sum()),
        "legacy_only": int(((a == 0) & (b == 1)).sum()),
        "kappa": kappa[:3],
        "jaccard": jaccard[:3],
        "band_cells": int(in_band.sum()),
        "decision": (
            "FAIL"
            if "FAIL" in decisions
            else "INCONCLUSIVE"
            if "INCONCLUSIVE" in decisions
            else "PASS"
        ),
    }
    return out


#: The tolerance of the parity rule (spec §6.9), relative above 1.
PARITY = 1e-4
#: The owner's pass values per route and output, beside ``MANIFEST.json``.
VALUES_FILE = "heat_pass_values.json"
#: Each pass value: the outcome's field, and whether the point estimate must be at
#: least the value (else at most, on its absolute value).
_MEASURES = {
    "ccc_min": ("ccc", True),
    "bias_max": ("bias", False),
    "kw_min": ("kw", True),
    "kappa_min": ("kappa", True),
}


def parity(
    code: str, ours: pd.DataFrame, key: str, *, reference_dir: Path | None = None
) -> dict[str, Any]:
    """``ours`` (columns ``key`` and ``key``) against legacy's run of ``code`` on
    legacy's grid, the cells of its index: ``off`` counts the cells further than
    ``PARITY`` apart (relative above 1) or with a value on one side only; both empty
    agrees. ``key`` is an input of ``TABLES`` or a sub-index."""
    table, column = TABLES.get(key, (f"guhvi_{key}", "equal_weighted_average"))
    grid = legacy_cells(code, "guhvi_guhvi", {}, reference_dir=reference_dir)
    theirs = legacy_cells(code, table, {column: "theirs"}, reference_dir=reference_dir)
    merged = (
        grid[["key"]]
        .merge(theirs[["key", "theirs"]], on="key", how="left")
        .merge(ours[["key", key]], on="key", how="left")
    )
    a, b = merged[key].to_numpy(float), merged["theirs"].to_numpy(float)
    has_a, has_b = np.isfinite(a), np.isfinite(b)
    both = has_a & has_b
    gap = np.abs(a - b)
    close = both & (gap <= PARITY * np.maximum(1.0, np.abs(b)))
    return {
        "n": len(merged),
        "off": int((~(close | (~has_a & ~has_b))).sum()),
        "max_abs": float(gap[both].max()) if both.any() else 0.0,
        "only_ours": int((has_a & ~has_b).sum()),
        "only_legacy": int((~has_a & has_b).sum()),
    }


def pass_values(
    route: str, *, reference_dir: Path | None = None
) -> dict[str, dict[str, float]]:
    """The owner's pass values for ``route``, per output and measure (``_MEASURES``);
    empty when none are set."""
    path = _dir(reference_dir) / VALUES_FILE
    if not path.is_file():
        return {}
    values: dict[str, dict[str, float]] = json.loads(path.read_text()).get(route, {})
    return values


def judge(outcomes: dict[str, Any], values: dict[str, dict[str, float]]) -> list[str]:
    """A line per pass value ``outcomes`` (``compare_heat``'s) miss, on the point
    estimate; an output with nothing to compare misses every value set for it, and an
    output with no value is not judged."""
    failed = []
    for output, measures in values.items():
        outcome = outcomes.get(output, {})
        if outcome.get("decision", "n/a") == "n/a":
            failed.append(f"{output}: nothing to compare")
            continue
        for measure, limit in measures.items():
            if measure not in _MEASURES:
                raise ValueError(f"{output}: no pass value {measure!r}")
            field, at_least = _MEASURES[measure]
            point = float(outcome[field][0])
            if at_least and point < limit:
                failed.append(f"{output}: {field} {point:g} < {limit:g}")
            elif not at_least and abs(point) > limit:
                failed.append(f"{output}: |{field}| {abs(point):g} > {limit:g}")
    return failed


def compare_green(
    code: str,
    green_aos_ids: set[int],
    ndvi: Path,
    *,
    reference_dir: Path | None = None,
) -> dict[str, Any]:
    """The replica's green parks (``green_aos_ids``) and annual NDVI raster (``ndvi``,
    on legacy's 50 m grid) against legacy's run of ``code``."""
    import geopandas as gpd
    import rasterio

    legacy = set(
        gpd.read_file(
            _dir(reference_dir) / f"{code}_R-A.gpkg",
            layer="large_public_urban_green_space",
        ).aos_id
    )
    with rasterio.open(_dir(reference_dir) / f"{code}_R-A_lpugs_ndvi50.tif") as src:
        reference = src.read(1).astype(float)
    with rasterio.open(ndvi) as src:
        ours = src.read(1).astype(float)
    valid = reference != _NODATA
    ours[ours == _NODATA] = np.nan
    seen = valid & np.isfinite(ours)
    difference = (ours - reference)[seen]
    return {
        "parks_both": sorted(legacy & green_aos_ids),
        "parks_ours_only": sorted(green_aos_ids - legacy),
        "parks_legacy_only": sorted(legacy - green_aos_ids),
        "pixels_compared": int(seen.sum()),
        "pixel_coverage": float(seen.sum() / valid.sum()),
        "pixel_bias": float(difference.mean()) if difference.size else float("nan"),
        "pixel_rmse": (
            float(np.sqrt(np.mean(difference**2))) if difference.size else float("nan")
        ),
    }


__all__ = [
    "BAND",
    "MARGINS_RAW",
    "TABLES",
    "ReferenceCity",
    "cell_keys",
    "cells_frame",
    "compare_green",
    "compare_heat",
    "has_reference",
    "legacy_cells",
    "reference_cities",
    "reference_dir",
    "reference_parks",
    "reference_region",
]
