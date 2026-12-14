"""Legacy's study setup, shared by the loaders that work on legacy's grids
(``heat_season``, the two hot-season composites and ``urban_heat`` under a legacy
method): the region and its buffer, ``heat_season``'s window and scale, and the two
back from a run's resolved parameters.

Apart from ``_layer_roles``, which the indicators' code hash reads and so imports no
reader.
"""

from __future__ import annotations

from typing import Any

from shapely import wkt

from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._layer_roles import HEAT_SEASON, season_of
from ghsci.spatial.geo import reproject


def study(
    upstreams: dict[str, Any], *, region_ref: str, buffered_ref: str, owner: str
) -> tuple[Any, Any, float]:
    """The region and its buffer (EPSG:4326), as the region loader wrote them, and
    the buffer's width in metres (0 when the region loader gives none)."""
    region = upstreams["region"]
    buffered = _upstreams.region_feature(region, buffered_ref, loader_name=owner)
    return (
        _upstreams.region_polygon(region, region_ref, loader_name=owner),
        _upstreams.decode_wkb_hex(buffered.geometry_wkb_hex),
        float((buffered.attributes_json or {}).get("buffer_m", 0.0)),
    )


def season_params(
    upstreams: dict[str, Any], *, method: str, owner: str
) -> dict[str, Any]:
    """What ``heat_season`` decided, for its dependants: the window, legacy's scale,
    the metric CRS and the season's year. Refused without ``heat_season``."""
    if HEAT_SEASON not in upstreams:
        raise ValueError(
            f"{owner} under {method} needs {HEAT_SEASON}'s window; "
            f"{HEAT_SEASON} did not run"
        )
    season = season_of(upstreams[HEAT_SEASON])
    start, end = season["window"]
    return {
        "window": (str(start), str(end)),
        "legacy_scale_m": float(season["scale_m"]),
        "metric_crs": str(season["metric_crs"]),
        "year": int(season["year"]),
    }


def year_of(p: Any, *, owner: str) -> int:
    """``p``'s year, which ``heat_season`` injects under a legacy method."""
    if p.year is None:
        raise ValueError(f"{owner}: resolve_runtime_params must run first")
    return int(p.year)


def regions(p: Any, *, owner: str) -> tuple[Any, Any]:
    """The region and its buffer (EPSG:4326) from ``p``'s resolved parameters."""
    if p.region_wkt is None or p.buffered_wkt is None:
        raise ValueError(f"{owner}: resolve_runtime_params must run first")
    return wkt.loads(p.region_wkt), wkt.loads(p.buffered_wkt)


def in_metric(crs: str, region: Any, buffered: Any) -> tuple[Any, Any]:
    """:func:`regions`' two shapes in ``crs``."""
    return (
        reproject(region, src_crs="EPSG:4326", dst_crs=crs),
        reproject(buffered, src_crs="EPSG:4326", dst_crs=crs),
    )


__all__ = ["in_metric", "regions", "season_params", "study", "year_of"]
