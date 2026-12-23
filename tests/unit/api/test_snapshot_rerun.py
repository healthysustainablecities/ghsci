"""A saved snapshot's settings, made to read only the files it keeps."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from shapely.geometry import box, mapping, shape

from ghsci._hashing import sha256_file
from ghsci.api.errors import SnapshotUnusableError
from ghsci.api.snapshot_rerun import kept_settings
from ghsci.catalog.resolution import resolve_project_sources_json
from ghsci.loaders.builtins.kept_layers import KEPT_NAME
from ghsci.settings import (
    ProjectConfig,
    RegionFromFile,
    RegionFromPlace,
)
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.sources import SourceSelection
from ghsci.testing.factories import make_project_config

pytestmark = pytest.mark.unit

# floats with no short decimal form: the region must come back to the bit
CITY = box(0.1 + 0.2, 1 / 3, 0.7, 2 / 3)
AREA = box(0.31, 0.34, 0.5, 0.5)


def _entry(role: str, **known: Any) -> dict[str, Any]:
    return {
        "role": role,
        "carried_over": False,
        "sources": {},
        "details": {},
        "stored": {},
    } | known


class _Snapshot:
    """A saved snapshot under construction: its files and its manifest."""

    def __init__(self, tmp_path: Path, config: ProjectConfig) -> None:
        self.blobs = tmp_path / "sha256"
        self.blobs.mkdir()
        self.kept = tmp_path / "kept"
        self.manifest: dict[str, Any] = {
            "settings": {
                "config": config.model_dump(mode="json", by_alias=True),
                "resolved_sources": json.loads(resolve_project_sources_json(config)),
            },
            "provenance": {"data_preparation": {"inputs": []}},
            "files": [],
        }
        # as a run writes them: the city and the area around it, which only
        # the reporting scope tells apart
        self.layer("region", [("around", CITY.buffer(0.1)), ("city", CITY)])
        scope = tmp_path / "scope.parquet"
        pq.write_table(
            pa.table({"feature_id": ["city"], "type_slug": ["region"]}), scope
        )
        self.file("results/scope.parquet", scope)

    def file(self, path: str, content: bytes | Path) -> str:
        """Keep ``content``; the hash it is kept under."""
        staged = self.blobs / "staged"
        data = content if isinstance(content, bytes) else content.read_bytes()
        staged.write_bytes(data)
        sha256 = sha256_file(staged)
        staged.rename(self.blobs / sha256)
        path = path.replace("<sha8>", sha256[:8])
        self.manifest["files"].append({"path": path, "sha256": sha256})
        return sha256

    def layer(self, name: str, rows: list[tuple[str, Any]]) -> None:
        source = self.blobs.parent / f"{name}.parquet"
        gpd.GeoDataFrame(
            {"id": [i for i, _ in rows], "name": [i for i, _ in rows]},
            geometry=[g for _, g in rows],
            crs="EPSG:4326",
        ).to_parquet(source)
        self.file(f"results/{name}.parquet", source)

    def record(self, *entries: dict[str, Any]) -> None:
        self.manifest["provenance"]["data_preparation"]["inputs"] += entries

    def settings(self) -> ProjectConfig:
        return ProjectConfig.model_validate(
            kept_settings(self.manifest, blobs=self.blobs, kept=self.kept)
        )


def _source(loader: str, **params: Any) -> SourceSelection:
    return SourceSelection.model_validate(
        {
            "loader": loader,
            "params": params,
            "metadata": {
                "title": "t",
                "attribution": "a",
                "license": "l",
                "citations": ["c"],
            },
        }
    )


def _snapshot(tmp_path: Path, **config: Any) -> _Snapshot:
    saved = _Snapshot(tmp_path, make_project_config(**config))
    osm = saved.file("inputs/osm/<sha8>-city.osm.pbf", b"osm")
    pop = saved.file("inputs/raster_grid/<sha8>-people.tif", b"people")
    saved.record(
        _entry("osm", sources={"": {"content_sha256": osm}}),
        _entry(
            "raster_grid",
            sources={
                "": {
                    "content_sha256": pop,
                    "metadata": {"dataset_id": "worldpop_r2025a_unconstrained"},
                }
            },
        ),
    )
    return saved


def _read(path: Any) -> bytes:
    return Path(str(path)).read_bytes()


def test_downloads_are_read_from_the_kept_files(tmp_path: Path) -> None:
    saved = _snapshot(
        tmp_path,
        population=_source(
            "raster_grid_loader",
            fetch={"provider": "worldpop", "year": 2026},
            dataset_id="worldpop_r2025a",
            value_semantics="count",
        ),
    )
    sources = saved.settings().sources
    osm, population = sources.osm.params, sources.population.params
    assert _read(osm["source_path"]) == b"osm"
    assert str(osm["source_path"]).endswith("city.osm.pbf")
    assert Path(osm["source_path"]).is_relative_to(saved.kept)
    assert _read(population.pop("source_path")) == b"people"
    assert population == {
        "dataset_id": "worldpop_r2025a_unconstrained",
        "value_semantics": "count",
        "validate_as_cog": False,
    }


def test_every_timetable_is_its_own_kept_file_with_its_own_days(
    tmp_path: Path,
) -> None:
    fetched = {"provider": "transitland", "feed_id": "f-bus", "dataset_id": "v1"}
    saved = _snapshot(
        tmp_path,
        gtfs=[
            _source("gtfs_loader", source_path="/gone/trams.zip", route_types=[0]),
            _source("gtfs_loader", fetch=fetched, representative_date="20260506"),
            _source("gtfs_loader", fetch=fetched, representative_date="20260506"),
            _source("gtfs_loader", source_path="/gone/ferries.zip"),
        ],
    )
    parts = {"upload:0": b"trams", "v1": b"buses", "upload:1": b"ferries"}
    saved.record(
        _entry(
            "gtfs",
            sources={
                part: {"content_sha256": saved.file("inputs/gtfs/<sha8>-f.zip", data)}
                for part, data in parts.items()
            },
        )
    )
    feeds = [entry.params for entry in saved.settings().sources.gtfs]
    assert [_read(feed.pop("source_path")) for feed in feeds] == [
        b"trams",
        b"buses",
        b"ferries",
    ]
    assert feeds == [{"route_types": [0]}, {"representative_date": "20260506"}, {}]


def test_a_place_is_the_boundary_the_results_were_made_in(tmp_path: Path) -> None:
    saved = _snapshot(
        tmp_path,
        region=RegionFromPlace(query="x", osm_type="relation", osm_id=1),
        buffer_m=1600,
    )
    region = saved.settings().region
    assert region.kind == "geojson"
    assert region.buffer_m == 1600
    assert shape(region.geojson).wkb == CITY.wkb


def test_uploaded_shapes_are_read_as_they_were(tmp_path: Path) -> None:
    saved = _snapshot(
        tmp_path,
        region=RegionFromFile(path="/gone/city.gpkg", where="kind == 'city'"),
        custom_areas=CustomAreasConfig(path="/gone/areas.gpkg", name_column="label"),
    )
    for role in ("region", "custom_areas"):
        sha256 = saved.file(f"inputs/{role}/<sha8>-{role}.gpkg", role.encode())
        saved.record(_entry(role, files=[{"sha256": sha256}]))
    config = saved.settings()
    assert config.custom_areas is not None
    assert _read(config.region.path) == b"region"
    assert config.region.where == "kind == 'city'"
    assert _read(config.custom_areas.path) == b"custom_areas"
    assert config.custom_areas.name_column == "label"


def test_uploads_that_are_gone_are_read_from_the_results(tmp_path: Path) -> None:
    saved = _snapshot(
        tmp_path,
        region=RegionFromFile(path="/gone/city.gpkg", layer="l"),
        custom_areas=CustomAreasConfig(
            path="/gone/areas.gpkg", name_column="label", where="kind == 'district'"
        ),
    )
    saved.layer("custom_area", [("North", AREA), ("South", CITY)])
    config = saved.settings()
    areas = config.custom_areas
    assert config.region.kind == "geojson" and areas is not None
    assert (areas.name_column, areas.where, areas.layer) == ("name", None, None)
    features = json.loads(_read(areas.path))["features"]
    assert [f["properties"]["name"] for f in features] == ["North", "South"]
    assert features[0]["geometry"] == json.loads(json.dumps(mapping(AREA)))


def test_the_kept_layers_say_what_their_loaders_need(tmp_path: Path) -> None:
    saved = _snapshot(tmp_path)
    saved.file("inputs/ndvi_year/ndvi.tif", b"ndvi")
    saved.file("inputs/urban_heat/lst_c.tif", b"lst")
    season = ["2025-06-01", "2025-09-01"]
    saved.record(
        _entry(
            "ndvi_year",
            details={"method": "reviewed", "year": 2025, "scenes_found": 3},
        ),
        _entry("urban_heat", details={"hot_season": season}),
    )
    saved.settings()
    assert json.loads((saved.kept / KEPT_NAME).read_text()) == {
        "ndvi_year": {
            "method": "reviewed",
            "period": ["2025-01-01", "2026-01-01"],
            "scenes_found": 3,
        },
        "urban_heat": {"hot_season": season},
    }
    assert _read(saved.kept / "ndvi_year" / "ndvi.tif") == b"ndvi"
    assert _read(saved.kept / "urban_heat" / "lst_c.tif") == b"lst"


def test_a_layer_carried_over_from_an_earlier_run_is_not_the_snapshots(
    tmp_path: Path,
) -> None:
    saved = _snapshot(tmp_path)
    saved.record(
        _entry("urban_heat", carried_over=True, details={"hot_season": ["a", "b"]})
    )
    saved.settings()
    assert json.loads((saved.kept / KEPT_NAME).read_text()) == {}


@pytest.mark.parametrize("damage", ["gone", "changed"])
def test_a_damaged_file_stops_it_before_anything_runs(
    tmp_path: Path, damage: str
) -> None:
    saved = _snapshot(tmp_path)
    (blob,) = (b for b in saved.blobs.iterdir() if b.read_bytes() == b"osm")
    blob.unlink()
    if damage == "changed":
        blob.write_bytes(b"other bytes")
    with pytest.raises(SnapshotUnusableError, match="city.osm.pbf"):
        saved.settings()
