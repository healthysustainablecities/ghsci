"""Legacy-shaped downloads: the three tables legacy GHSCI writes to its GeoPackage.

``indicators_region``, the grid summary and ``indicators_sample_points``, with
legacy's column names (``indicators.yml`` ``output``; ``_09_urban_covariates``
for the region's basic attributes; ``_11_neighbourhood_analysis`` for the
sample points), filled from one published generation snapshot. Nothing is
computed here: a column is a stored result renamed (:data:`LEGACY_COLUMNS`).

The grid and the region read the snapshot's long results table, the sample
points its ``sample_point`` layer joined on ``feature_id`` with the per-point
file. The grid reads ``pct_access_500m_*``, the published figures, never the
``grid_distance_*`` measurement. A slug the project did not compute (no GTFS,
say) is an empty column, as legacy writes one.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from ghsci.analytics.snapshots import GenerationSnapshot
from ghsci.spatial.geoparquet import GEOMETRY_COLUMN
from ghsci.spatial.snapshots import SAMPLE_POINT_RESULTS_NAME

LegacyFormat = Literal["geoparquet", "gpkg"]

#: legacy's nine access categories (``indicators.yml`` ``output``)
_ACCESS = (
    "fresh_food_market",
    "convenience",
    "pt_osm_any",
    "public_open_space_any",
    "public_open_space_large",
    "pt_gtfs_any",
    "pt_gtfs_freq_30",
    "pt_gtfs_freq_20",
    "pt_any",
)
#: the ones legacy routes to (``nearest_node_analyses`` ``output_names``);
#: ``pt_any`` is the larger of two scores, with no distance of its own
_ROUTED = _ACCESS[:-1]

#: layer -> legacy column -> the GHSCI slug it holds, in legacy's column order.
#: Per layer, because one legacy name means two things: the grid's
#: ``local_walkability`` is the cell's, the region's the cells' unweighted mean.
LEGACY_COLUMNS: dict[str, dict[str, str]] = {
    "indicators_region": {
        "Area (sqkm)": "region_area_sqkm",
        "Population estimate": "region_population",
        "Population per sqkm": "pop_per_sqkm",
        "Intersections": "intersection_count",
        "Intersections per sqkm": "intersections_per_sqkm",
        "urban_sample_point_count": "urban_sample_point_count",
        **{
            f"pop_pct_access_500m_{k}_score": f"pop_pct_access_500m_{k}_score"
            for k in _ACCESS
        },
        "pop_nh_pop_density": "pop_nh_pop_density",
        "pop_nh_intersection_density": "pop_nh_intersection_density",
        "pop_daily_living": "pop_daily_living",
        "pop_walkability": "pop_walkability",
        "local_nh_population_density": "mean_nh_pop_density",
        "local_nh_intersection_density": "mean_nh_intersection_density",
        "local_daily_living": "mean_daily_living",
        "local_walkability": "mean_walkability",
    },
    "indicators_grid": {
        "area_sqkm": "grid_area_sqkm",
        "pop_est": "grid_population",
        "pop_per_sqkm": "population_per_sqkm",
        "intersection_count": "grid_intersection_count",
        "intersections_per_sqkm": "grid_intersections_per_sqkm",
        "urban_sample_point_count": "grid_sample_point_count",
        **{f"pct_access_500m_{k}_score": f"pct_access_500m_{k}_score" for k in _ACCESS},
        "local_nh_population_density": "local_nh_population_density",
        "local_nh_intersection_density": "local_nh_intersection_density",
        "local_daily_living": "local_daily_living",
        "local_walkability": "local_walkability",
    },
    "indicators_sample_points": {
        **{f"sp_nearest_node_{k}": f"sp_distance_{k}_m" for k in _ROUTED},
        "sp_local_nh_avg_pop_density": "sp_local_nh_avg_pop_density",
        "sp_local_nh_avg_intersection_density": "sp_local_nh_avg_intersection_density",
        **{f"sp_access_{k}_score": f"sp_access_{k}_score" for k in _ACCESS},
        "sp_daily_living_score": "sp_daily_living_score",
        "sp_walkability_index": "sp_walkability_index",
    },
}

#: What each table leaves out or does differently from legacy's, and why:
#: stamped on the file (``differences``), and said in the Download panel.
LEGACY_DIFFERENCES: dict[str, str] = {
    "indicators_region": (
        "No Continent column and no urban-centre (GHS UCDB) covariates: GHSCI "
        "holds neither."
    ),
    "indicators_grid": (
        "The cells of the analysis region holding at least one sample point, as "
        "legacy. Except under legacy_v4_16, a border cell's people are weighted "
        "by its share inside the region, where legacy kept a cell whole at 10 % "
        "overlap and dropped it below."
    ),
    "indicators_sample_points": (
        "No edge_ogc_fid column: GHSCI's street network has no such id. grid_id "
        "is the point's grid cell (its stored containment edge); as in legacy, a "
        "cell under legacy_v4_16's 10 % rule has no indicators_grid row."
    ),
}

#: each layer's id column, its name in legacy
_ID = {
    "indicators_region": None,
    "indicators_grid": "grid_id",
    "indicators_sample_points": "point_id",
}
_DISTANCE_PREFIX = "sp_nearest_node_"


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def per_point_unavailable(snapshot: GenerationSnapshot) -> str | None:
    """Why the snapshot has no per-point file, or None when it has one."""
    entry = snapshot.manifest.get("files", {}).get(SAMPLE_POINT_RESULTS_NAME)
    if entry is None:
        return "this analysis wrote no per-point results; run the analysis again"
    reason = entry.get("missing_reason")
    if reason:
        return str(reason)
    import pyarrow.parquet as pq

    names = pq.read_schema(snapshot.directory / SAMPLE_POINT_RESULTS_NAME).names
    if "grid_id" not in names:
        return (
            "the per-point file predates its grid cell column (grid_id); "
            "run the analysis again"
        )
    return None


def missing_slugs(
    snapshot: GenerationSnapshot, layer: str, network_mode: str
) -> list[str]:
    """What the table needs and the snapshot does not hold: the grid's
    ``grid_sample_point_count``, which picks its cells (legacy writes only cells
    holding a sample point). Without it the grid would come out empty."""
    if layer != "indicators_grid":
        return []
    with snapshot.session() as con:
        row = con.execute(
            "SELECT count(*) FROM indicator_results "
            "WHERE indicator_slug = 'grid_sample_point_count' "
            "AND (network_mode = ? OR network_mode IS NULL)",
            [network_mode],
        ).fetchone()
    return [] if row and row[0] else ["grid_sample_point_count"]


def layer_result_set(
    snapshot: GenerationSnapshot, layer: str, network_mode: str
) -> str | None:
    """A result set the layer's values come from: what its methodology and
    software are read from. None when the snapshot holds none of them."""
    slugs = sorted(set(LEGACY_COLUMNS[layer].values()))
    if layer == "indicators_sample_points":
        import pyarrow.parquet as pq

        metadata = pq.read_schema(snapshot.directory / SAMPLE_POINT_RESULTS_NAME)
        found = metadata.metadata or {}
        return next(
            (found[s.encode()].decode() for s in slugs if s.encode() in found), None
        )
    with snapshot.session() as con:
        row = con.execute(
            "SELECT min(result_set_id) FROM indicator_results "  # noqa: S608
            f"WHERE indicator_slug IN ({', '.join('?' for _ in slugs)}) "
            "AND network_mode = ?",
            [*slugs, network_mode],
        ).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _scoped(con: Any, grain: str) -> str:
    """The snapshot's reporting scope for ``grain`` as a predicate on ``id``,
    TRUE when it has none (no analysis region narrower than the layers)."""
    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    if "scope" not in tables:
        return "TRUE"
    return f"CAST(l.id AS VARCHAR) IN (SELECT feature_id FROM scope WHERE type_slug = '{grain}')"  # noqa: S608 - grain is a constant


def _summary_sql(con: Any, layer: str) -> str:
    """The region or grid table: the layer's features in scope, each with its
    results pivoted to legacy's columns. The region keeps only the feature its
    results are on (the analysis region, not the buffer)."""
    columns = LEGACY_COLUMNS[layer]
    grain = "grid_cell" if layer == "indicators_grid" else "region"
    slugs = ", ".join(f"'{slug}'" for slug in sorted(set(columns.values())))
    pivot = ", ".join(
        f"max(value_numeric) FILTER (WHERE indicator_slug = '{slug}') AS {_quoted(name)}"
        for name, slug in columns.items()
    )
    picked = ", ".join(f"w.{_quoted(name)}" for name in columns)
    identity = (
        "CAST(l.id AS VARCHAR) AS grid_id, "
        if layer == "indicators_grid"
        else 'CAST(? AS VARCHAR) AS "Country", '
        'CAST(? AS VARCHAR) AS "ISO 3166-1 alpha-2", '
    )
    # legacy's grid inner-joins the sample-point count (_12_aggregation
    # calc_grid_pct_sp_indicators): every cell it writes holds a sample point
    counted = (
        ' AND w."urban_sample_point_count" > 0' if layer == "indicators_grid" else ""
    )
    return (
        f"WITH w AS (SELECT feature_id, {pivot} FROM indicator_results "  # noqa: S608 - constant names
        f"WHERE indicator_slug IN ({slugs}) "
        "AND (network_mode = ? OR network_mode IS NULL) GROUP BY feature_id) "
        f"SELECT {identity}CAST(? AS VARCHAR) AS study_region, {picked}, "
        f"l.{GEOMETRY_COLUMN} FROM {grain} l JOIN w "
        f"ON w.feature_id = CAST(l.id AS VARCHAR) WHERE {_scoped(con, grain)}"
        f"{counted}"
    )


def _sample_point_sql(con: Any, *, round_distances: bool) -> str:
    """The points in the analysis region (legacy's ``urban_sample_points``),
    each with its per-point results renamed. A slug the file lacks is null."""
    held = {r[0] for r in con.execute("DESCRIBE sample_point_results").fetchall()}

    def column(name: str, slug: str) -> str:
        if slug not in held:
            value = "CAST(NULL AS DOUBLE)"
        elif round_distances and name.startswith(_DISTANCE_PREFIX):
            # legacy_v4_16: whole metres in a float column, as legacy writes them.
            # It rounds the node distances to Int64, null beyond its cutoff
            # (_11_neighbourhood_analysis.calculate_poi_accessibility), then casts
            # every value column of the written table to float
            # (calculate_sample_point_indicators, ``columns[3:].astype(float)``).
            value = f"round(r.{_quoted(slug)})"
        else:
            value = f"r.{_quoted(slug)}"
        return f"{value} AS {_quoted(name)}"

    picked = ", ".join(
        column(name, slug)
        for name, slug in LEGACY_COLUMNS["indicators_sample_points"].items()
    )
    # grid_id: the point's stored grid cell (the per-point file's column), the
    # one grid_sample_point_count counts it in, so it is a row of the grid table.
    # The analysis region: the region feature results are on, not the buffer.
    return (
        "SELECT CAST(l.id AS VARCHAR) AS point_id, r.grid_id, "  # noqa: S608 - constant names
        f"{picked}, l.{GEOMETRY_COLUMN} "
        "FROM sample_point l JOIN sample_point_results r "
        "ON r.feature_id = CAST(l.id AS VARCHAR) "
        f"WHERE ST_Intersects(l.{GEOMETRY_COLUMN}, (SELECT ST_Union_Agg(g.{GEOMETRY_COLUMN}) "
        "FROM region g WHERE CAST(g.id AS VARCHAR) IN "
        "(SELECT feature_id FROM indicator_results)))"
    )


def write_legacy_layer(
    snapshot: GenerationSnapshot,
    layer: str,
    *,
    fmt: LegacyFormat,
    output_path: Path,
    study_region: str,
    country_code: str | None,
    network_mode: str,
    round_distances: bool,
    metadata: Mapping[str, Any],
) -> None:
    """Write ``layer`` of ``snapshot`` to ``output_path`` in ``fmt``.

    ``metadata`` (lowercase keys) is stamped on the file: as GeoParquet
    key-value pairs (JSON values), as the GeoPackage layer's description (one
    JSON object). ``round_distances``: the ``legacy_v4_16`` shape of the
    distances (whole metres, float, as legacy writes them). ``country_code``
    (ISO 3166-1 alpha-2) fills the region's country columns, the name in
    English (CLDR); null without one. The table's :data:`LEGACY_DIFFERENCES`
    entry is stamped as ``differences``."""
    from babel import Locale

    from ghsci.storage.duckdb.geoparquet import write_geopackage, write_geoparquet

    with snapshot.session() as con:
        if layer == "indicators_sample_points":
            sql = _sample_point_sql(con, round_distances=round_distances)
            params: list[Any] = []
        elif layer == "indicators_region":
            sql = _summary_sql(con, layer)
            country = Locale("en").territories.get(country_code or "")
            params = [network_mode, country, country_code, study_region]
        else:
            sql = _summary_sql(con, layer)
            params = [network_mode, study_region]
        metadata = {**metadata, "differences": LEGACY_DIFFERENCES[layer]}
        if fmt == "gpkg":
            write_geopackage(
                con,
                select_sql=sql,
                params=params,
                output_path=output_path,
                layer_name=layer,
                description=json.dumps(dict(metadata), sort_keys=True),
            )
            return
        key = _ID[layer]
        write_geoparquet(
            con,
            select_sql=sql,
            params=params,
            output_path=output_path,
            key=(key,) if key else (),
            file_metadata={k: json.dumps(v) for k, v in metadata.items()},
        )


__all__ = [
    "LEGACY_COLUMNS",
    "LEGACY_DIFFERENCES",
    "LegacyFormat",
    "layer_result_set",
    "missing_slugs",
    "per_point_unavailable",
    "write_legacy_layer",
]
