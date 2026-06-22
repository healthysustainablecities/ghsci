"""Tier-5 parity — OpenSpaceLoader vs the frozen legacy ``aos_public`` (733).

The robust legacy-equivalence gate AND an empirical decomposition of the gap. We
run our loader on the real Las Palmas OSM extract and match its public-AOS output
1:1 against the legacy answer key (``aos_public`` in the reference buffer GPKG,
733 features) by greedy max-IoU pairing, in two modes:

- **production** — the shipped config: study region buffered by
  ``region.buffer_m`` (default 1600 m — what the resolver wires to EVERY
  acquisition loader, open_space included) and computed in the project metric CRS
  (Las Palmas: EPSG:5635, REGCAN95/LAEA — legacy's CRS). This is the gate.
- **buffer-disabled** — ``region.buffer_m=0``, kept only to *show* the AOI
  effect; not representative of production.

What the gap is (measured, not guessed):
- buffer-disabled → production is the AOI-extent effect: the legacy reference is
  over the 1600 m-buffered region, so an unbuffered run is missing the buffer
  ring (~100 ha, incl. one 95 ha peripheral nature reserve). With the buffer on —
  production behaviour — that vanishes.
- The residual after the production config (~8/733) is NOT polygon detection:
  QuackOSM was verified to already polygonize the same area keys osm2pgsql does
  (leisure/landuse/natural/water/amenity/boundary), so the polygon sets match.
  The residual is **multipolygon-relation assembly** (osmium vs osm2pgsql) +
  **GEOS-version floating point** — irreducible while v2 uses a different OSM
  reader + spatial engine.

Opt-in / slow tier (``make test-parity``); skips when the legacy checkout +
reference outputs are absent (handled by the session fixtures).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.ops
import shapely.wkb
from shapely.strtree import STRtree

from ghsci.loaders.builtins._geo import reproject
from ghsci.loaders.builtins.open_space import OpenSpaceLoader, OpenSpaceLoaderParams
from ghsci.loaders.builtins.osm import OsmLoader, OsmLoaderParams
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext, RawAsset
from ghsci.roi._geometry import buffer_polygon, coerce_to_polygonal
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite

pytestmark = pytest.mark.parity

_LEGACY_CRS = "EPSG:5635"  # REGCAN95 / LAEA — legacy's projected CRS for Las Palmas


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _region_polygon_4326(region_gpkg: Path) -> Any:
    import geopandas as gpd

    gdf = gpd.read_file(region_gpkg)
    if gdf.crs is not None and gdf.crs.to_epsg() != 4326:
        gdf = gdf.to_crs("EPSG:4326")
    return coerce_to_polygonal(gdf.geometry.union_all(), context="las palmas region")


def _standardized_osm_parquet(osm_pbf: Path, clip_4326: Any, tmp_path: Path) -> Path:
    """Run OsmLoader.standardize once over ``clip_4326``'s bbox (QuackOSM, all
    tags) → the Standardized GeoParquet both derive runs read."""
    minx, miny, maxx, maxy = clip_4326.bounds
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        params=OsmLoaderParams(
            aoi_bbox=(minx, miny, maxx, maxy), keep_all_tags=True
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    for d in (ctx.raw_dir, ctx.standardized_dir, ctx.work_dir):
        d.mkdir(parents=True, exist_ok=True)
    raw = RawAsset(
        path=osm_pbf,
        content_sha256=_sha256(osm_pbf),
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        original_name=osm_pbf.name,
    )
    return Path(OsmLoader().standardize(ctx, raw).path)


def _region_upstream(region_4326: Any) -> LoaderRunResult:
    feat = FeatureWrite(
        feature_type_id=uuid4(),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(region_4326).hex().upper(),
        source_record_ref="project_region",
        valid_from=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=feat.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feat]},
    )


def _osm_upstream(parquet_path: Path) -> LoaderRunResult:
    from ghsci.loaders.types import StandardizedAsset

    return LoaderRunResult(
        loader_cls=type("FakeOsm", (), {}),
        spec=LoaderSpec(
            provider="OpenStreetMap",
            integration_role="osm",
            transformation_steps=["raw_fetch", "standardize", "to_curated"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={},
        standardized_asset=StandardizedAsset(
            path=parquet_path,
            contract="vector_v1",
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
        ),
    )


def _public_aos_in_5635(
    parquet: Path, region_4326: Any, metric_crs: str | None, tmp_dir: Path
) -> list[Any]:
    """Derive public AOS clipped to ``region_4326`` (classification CRS =
    ``metric_crs`` or auto-UTM), returned as geometries in the legacy CRS 5635."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    ctx = LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=tmp_dir / "r",
        standardized_dir=tmp_dir / "s",
        work_dir=tmp_dir / "w",
        params=OpenSpaceLoaderParams(
            feature_type_id=str(uuid4()), metric_crs=metric_crs
        ).model_dump(),
        started_at=datetime.now(UTC),
    )
    batch = OpenSpaceLoader().derive(
        ctx, {"region": _region_upstream(region_4326), "osm": _osm_upstream(parquet)}
    )
    return [
        reproject(
            shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)),
            src_crs="EPSG:4326",
            dst_crs=_LEGACY_CRS,
        )
        for f in batch.features
    ]


def _iou(a: Any, b: Any) -> float:
    inter = a.intersection(b).area
    if inter == 0:
        return 0.0
    union = a.area + b.area - inter
    return inter / union if union > 0 else 0.0


def _match(label: str, ours: list[Any], legacy: list[Any]) -> dict[str, Any]:
    """Greedy 1:1 max-IoU match of ``ours`` against ``legacy`` (both in 5635)."""
    tree = STRtree(ours)
    used: set[int] = set()
    ious: list[float] = []
    matched_legacy_area = matched_ours_area = unmatched_legacy_area = 0.0
    for lg in legacy:
        best_j, best = -1, 0.0
        for j in tree.query(lg, predicate="intersects"):
            jj = int(j)
            if jj in used:
                continue
            v = _iou(lg, ours[jj])
            if v > best:
                best, best_j = v, jj
        if best_j >= 0 and best > 0.0:
            used.add(best_j)
            ious.append(best)
            matched_legacy_area += lg.area / 1e4
            matched_ours_area += ours[best_j].area / 1e4
        else:
            unmatched_legacy_area += lg.area / 1e4
    ious.sort()
    m = len(ious)
    return {
        "label": label,
        "ours": len(ours),
        "legacy": len(legacy),
        "matched": m,
        "mean_iou": sum(ious) / m if m else 0.0,
        "median_iou": ious[m // 2] if m else 0.0,
        "matched_area_ratio": matched_ours_area / max(matched_legacy_area, 1e-9),
        "unmatched_legacy_area": unmatched_legacy_area,
    }


def _fmt(r: dict[str, Any]) -> str:
    return (
        f"  [{r['label']}] ours={r['ours']} legacy={r['legacy']} "
        f"matched={r['matched']} ({r['matched'] / r['legacy']:.1%})  "
        f"meanIoU={r['mean_iou']:.3f}  "
        f"matched-area-ratio={r['matched_area_ratio']:.3f}  "
        f"unmatched-legacy-area={r['unmatched_legacy_area']:.1f}ha\n"
    )


def test_open_space_matches_legacy_aos_public(
    las_palmas_inputs: Any,
    las_palmas_reference: Any,
    tmp_path: Path,
) -> None:
    import geopandas as gpd

    region_4326 = _region_polygon_4326(las_palmas_inputs.region_gpkg)
    buffered_4326 = buffer_polygon(region_4326, 1600.0, crs=_LEGACY_CRS)

    # Standardize ONCE over the buffered (larger) extent; both runs read it.
    parquet = _standardized_osm_parquet(
        las_palmas_inputs.osm_pbf, buffered_4326, tmp_path
    )
    legacy_gdf = gpd.read_file(
        las_palmas_reference.buffer_gpkg, layer="aos_public"
    ).to_crs(_LEGACY_CRS)
    legacy = list(legacy_gdf.geometry)

    base = _match(
        "buffer-disabled: region.buffer_m=0 (illustrative)",
        _public_aos_in_5635(parquet, region_4326, None, tmp_path / "base"),
        legacy,
    )
    aligned = _match(
        "production: region.buffer_m=1600 (default) + EPSG:5635",
        _public_aos_in_5635(parquet, buffered_4326, _LEGACY_CRS, tmp_path / "aln"),
        legacy,
    )

    # --- 95-ha attribution: is the largest legacy AOS an AOI artifact? -------
    largest = max(legacy, key=lambda g: g.area)
    region_5635 = reproject(region_4326, src_crs="EPSG:4326", dst_crs=_LEGACY_CRS)
    buffered_5635 = reproject(buffered_4326, src_crs="EPSG:4326", dst_crs=_LEGACY_CRS)
    in_unbuffered = largest.intersects(region_5635)
    in_buffered = largest.intersects(buffered_5635)

    report = (
        "\n=== OpenSpace ↔ legacy aos_public — gap decomposition ===\n"
        + _fmt(base)
        + _fmt(aligned)
        + f"  AOI+CRS effect (buffer-disabled→production matched): "
        f"+{aligned['matched'] - base['matched']} features\n"
        f"  irreducible residual after alignment: "
        f"{aligned['legacy'] - aligned['matched']} unmatched "
        f"(reader: osm2pgsql vs QuackOSM + GEOS float)\n"
        f"  largest legacy AOS ({largest.area / 1e4:.1f} ha): "
        f"intersects unbuffered region={in_unbuffered}, "
        f"intersects 1600m-buffered={in_buffered}\n"
    )
    print(report)

    # The largest legacy AOS is an AOI artifact: outside our default clip,
    # inside legacy's buffered extent.
    assert not in_unbuffered, f"largest legacy AOS is inside our default AOI.{report}"
    assert in_buffered, f"largest legacy AOS is outside the buffered AOI too.{report}"

    # Aligning AOI+CRS closes the reducible gap: it brought ~99 ha of unmatched
    # legacy area down to <1 ha and lifted the match rate to ~99%.
    assert aligned["matched"] >= base["matched"], f"alignment regressed.{report}"
    assert aligned["unmatched_legacy_area"] < 5.0, (
        f"AOI alignment should leave <5 ha unmatched (was ~100 ha unaligned); "
        f"the residual is feature count, not area.{report}"
    )

    # Primary equivalence gate, on the aligned (apples-to-apples) run. Bounds
    # locked to the 2026-06 measured floor (matched 98.9%, mean IoU 0.994, area
    # ratio 1.096). The ~10% area ratio is area-weighted skew from a handful of
    # large AOS the two OSM readers assemble differently — the irreducible
    # reader residual; per-feature agreement (mean IoU) stays ~1.0.
    assert aligned["matched"] / aligned["legacy"] >= 0.97, f"match rate.{report}"
    assert aligned["mean_iou"] >= 0.99, f"matched geometry agreement.{report}"
    assert 0.90 <= aligned["matched_area_ratio"] <= 1.15, f"area drift.{report}"
