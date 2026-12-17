"""Cross-engine parity for the GeoParquet snapshot export.

The contract suite proves each adapter honours the port. This proves the two
adapters produce the SAME FILE CONTENT for the same data — which is the claim
the analytics lane actually rests on, because a snapshot written by the server
edition and one written by the local edition are supposed to be
interchangeable inputs to the same DuckDB analysis.

What parity means here, precisely, and why it is not byte equality:

* Row sequence, column names and column types must match exactly. Both editions
  write through the one GeoParquet writer, which orders by each geometry's
  Hilbert index and then the id's text form, so this is a real assertion, not a
  sorted() comparison hiding a difference. The cells sit apart, so the sequence
  is the curve's rather than the ids'.
* Values must match exactly — these are the same doubles out of the same
  arithmetic, so approximate comparison would only hide a bug.
* Geometry must match as WKB bytes. Both engines store EPSG:4326 for this
  layer and neither reprojects it, so the transform is an identity and the
  bytes are comparable. (A layer stored in a metric CRS would go through two
  different PROJ builds and need a tolerance; `grid_cell` does not.)
* File bytes are NOT compared. The writer is shared, but what reaches it is
  not: one edition hands it a query, the other an Arrow stream, and nothing
  promises the two land in identical pages. Same-engine byte stability is
  asserted in the contract suite, which is where it belongs.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import shapely
from shapely.geometry import box

from ghsci.spatial.snapshots import (
    SnapshotLayerSpec,
    materialize_generation_snapshots,
    snapshots_root,
)
from ghsci.storage.duckdb.spatial_session import spatial_session
from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.grid import LATTICE, write_layer

# Unit squares in a 4 x 4 extent. Cells 0 and 2 share the lower-left quadrant
# and cell 1 is in the upper-right one, so id order leaves a quadrant and comes
# back to it, which no Hilbert curve does, whatever its orientation.
_CORNERS = [(0, 0), (3, 3), (1, 0), (2, 2), (0, 3)]
_CELLS = len(_CORNERS)

# Ids are pinned rather than minted. Each backend allocates its own uuid7 on
# insert, so identical inputs would otherwise produce files that differ in
# every id — and a parity check that had to ignore the join key would not be
# checking much. `FeatureWrite.id` is the supported pre-allocation seam.
_IDS = [
    FeatureId(UUID(f"00000000-0000-7000-8000-{index:012d}")) for index in range(_CELLS)
]


def _seed_layer(backend: Any) -> list[str]:
    """Identical rows on either engine; returns the feature ids as text."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    run = ingestion_run(backend)
    features = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                id=_IDS[index],
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=shapely.to_wkb(box(x, y, x + 1, y + 1), hex=True),
                source_record_ref=f"cell-{index}",
                attributes_json={"row": -y, "col": x},
                valid_from=datetime.now(UTC),
            )
            for index, (x, y) in enumerate(_CORNERS)
        ]
    )
    backend.grid_layers.record_grid(LATTICE)
    # Distinct per square: a constant would pass even if the two exports paired
    # values with the wrong features.
    people = {feature.id: float(i * 10) for i, feature in enumerate(features)}
    write_layer(backend, "population_total", people)
    assert [f.id for f in features] == _IDS, "backend did not honour pinned ids"
    return [str(f.id) for f in features]


def _export(kind: str, tmp_path: Path) -> Path:
    with open_backend(kind, tmp_path) as backend:
        project = open_project(backend).backend
        _seed_layer(project)
        materialize_generation_snapshots(
            project_backend=project,
            artifact_root=tmp_path / "artifacts",
            data_generation="g",
            phase="geometry",
            layers=(
                SnapshotLayerSpec("grid_cell", include_grid_layer="population_total"),
            ),
        )
    return snapshots_root(tmp_path / "artifacts") / "g" / "grid_cell.parquet"


@pytest.mark.integration
def test_both_engines_export_the_same_snapshot(tmp_path: Path) -> None:
    duck_out = _export("duckdb", tmp_path / "duckdb-home")
    pg_out = _export("postgres", tmp_path / "postgres-home")

    read = "SELECT id, population_total, ST_AsWKB(geometry) AS wkb FROM read_parquet(?)"
    describe = "DESCRIBE SELECT * FROM read_parquet(?)"
    # Read through the same seam the analytics lane uses, rather than a bare
    # `import duckdb` (which the project bans outside its DuckDB adapter).
    with spatial_session() as con:
        duck_rows = con.execute(read, [str(duck_out)]).fetchall()
        pg_rows = con.execute(read, [str(pg_out)]).fetchall()
        # Column names and logical types, before any value comparison: a file
        # disagreeing on shape would otherwise fail as a confusing value
        # mismatch.
        duck_shape = con.execute(describe, [str(duck_out)]).fetchall()
        pg_shape = con.execute(describe, [str(pg_out)]).fetchall()

    assert len(duck_rows) == _CELLS
    assert duck_shape == pg_shape
    # Sequence included — both editions write Hilbert order, so this compares
    # the files as written rather than as re-sorted.
    assert duck_rows == pg_rows
    assert [r[0] for r in duck_rows] != sorted(r[0] for r in duck_rows)
