"""Plan P5 gate — columnar apply == row apply at the database level.

The same derive inputs are applied twice against fresh project backends:
once as the row ``CuratedWriteBatch`` (``derive``), once as the
``ColumnarCuratedBatch`` (``derive_columnar``). The persisted end-state must
be identical row-for-row — ids, geometry, attributes, relationships — and
``digest_current_features`` (the loader no-op reuse key material) must agree.
An identical columnar re-apply must be a branch-1 no-op preserving every id.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.sample_point import (
    SamplePointLoader,
    SamplePointLoaderParams,
)
from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarRelationships,
)
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.errors import CycleDetectedError
from ghsci.storage.ids import ConfigSnapshotId, IngestionRunId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.feature_seed import seed_source
from tests.contract.test_sample_point_loader_contract import (
    _make_grid_upstream,
    _make_network_upstream,
    _make_region_upstream,
    _seed_sample_point_feature_type_and_source,
)


def _run(
    backend_kind: str,
    tmp_path: Path,
    sub: str,
    columnar: bool,
    reapply: bool = False,
    change_first: bool = False,
    restricted: bool = False,
) -> tuple[Any, Any, dict[str, Any]]:
    from uuid import uuid4 as _uuid4

    from ghsci.storage.ids import ProjectId

    root = tmp_path / sub
    root.mkdir()
    project_id = ProjectId(_uuid4())
    with open_backend(backend_kind, root) as b:
        backend = open_project(b, project_id).backend
        region_upstream = _make_region_upstream(backend)
        network_upstream = _make_network_upstream(backend, root)
        grid_upstream = _make_grid_upstream(backend)
        sp_ftype, sp_source = _seed_sample_point_feature_type_and_source(backend)
        ctx = _ctx(root, project_id, sp_source.id, sp_ftype.id)
        upstreams = {
            "region": region_upstream,
            "network": network_upstream,
            "raster_grid": grid_upstream,
        }
        loader = SamplePointLoader()
        if columnar:
            batch = loader.derive_columnar(ctx, upstreams)
            assert isinstance(batch, ColumnarCuratedBatch)
        else:
            batch = loader.derive(ctx, upstreams)
        if restricted:
            # Force the runtime role so row-level security is ACTIVE for the
            # apply. On Postgres this selects the unnest writer, because
            # `COPY FROM` is not supported with RLS; the owner path takes COPY.
            #
            # Assuming that role is a privilege this test's own login may not
            # hold. A development database usually connects as a superuser that
            # can `SET ROLE` to anything; the deploy gate's database connects as
            # an ordinary owner that cannot. Skip there rather than fail — the
            # alternative is a test that passes locally and blocks every
            # deployment, which is precisely what it did.
            import psycopg

            with backend.unit_of_work():
                with backend._connections.connection() as conn:
                    try:
                        conn.execute("SET LOCAL ROLE ghsci_app")
                    except psycopg.errors.InsufficientPrivilege:
                        pytest.skip(
                            "this login cannot SET ROLE ghsci_app, so the RLS "
                            "write path cannot be exercised here"
                        )
                    conn.execute(
                        "SELECT set_config('ghsci.principal', 'apply-parity', true)"
                    )
                    assert conn.execute(
                        "SELECT row_security_active('feature'::regclass)"
                    ).fetchone()[0]
                applied = backend.apply_curated_write_batch(batch)
        else:
            applied = backend.apply_curated_write_batch(batch)
        extra: dict[str, Any] = {"applied": applied}
        if reapply:
            extra["ids_before"] = {
                row.source_record_ref: str(row.id)
                for row in backend.feature.list_current_features(
                    feature_type_slug="sample_point"
                )
            }
            extra["digest1"] = backend.feature.digest_current_features(
                feature_type_slug="sample_point"
            )
            batch2 = (
                loader.derive_columnar(ctx, upstreams)
                if columnar
                else (loader.derive(ctx, upstreams))
            )
            if change_first:
                assert isinstance(batch2, ColumnarCuratedBatch)
                attributes = [dict(value) for value in batch2.features.attributes_json]
                attributes[0]["contract_change"] = True
                batch2.features.attributes_json = attributes
                extra["changed_ref"] = batch2.features.source_record_ref[0]
            extra["applied2"] = backend.apply_curated_write_batch(batch2)
            extra["digest2"] = backend.feature.digest_current_features(
                feature_type_slug="sample_point"
            )
        rows = backend.feature.list_current_features(feature_type_slug="sample_point")
        digest = backend.feature.digest_current_features(
            feature_type_slug="sample_point"
        )
        cells = backend.feature.list_current_features(feature_type_slug="grid_cell")
        rels = {
            (str(r.parent_feature_id), str(r.child_feature_id))
            for r in backend.feature_relationship.list_relationships_by_kind(
                relationship_kind="spatial_containment",
                child_type_slug="sample_point",
            )
        }
        extra.update({"rels": rels, "cells": cells})
        # Zero-orphan audit material: the full-sweep ports return how many
        # rows they retired. A scoped per-batch sweep that missed any of its
        # own retirements would leave residue for these to find.
        extra["audit_orphans"] = (
            backend.observation.retire_current_for_retired_features(),
            backend.feature_relationship.retire_current_for_retired_features(),
        )
        return (rows, digest, extra)


def _ctx(root: Path, project_id: Any, source_id: Any, ftype_id: Any) -> Any:
    from ghsci.loaders.types import LoaderContext

    return LoaderContext(
        project_id=project_id,
        source_id=source_id,
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=root / "raw",
        standardized_dir=root / "std",
        work_dir=root / "work",
        params=SamplePointLoaderParams(
            feature_type_id=str(ftype_id),
            interval_m=30.0,
            grid_crs="EPSG:3857",
        ).model_dump(),
        started_at=datetime.now(UTC),
    )


def test_columnar_apply_matches_row_apply(backend_kind: str, tmp_path: Path) -> None:
    row_rows, _row_digest, row_extra = _run(
        backend_kind, tmp_path, "rowpath", columnar=False
    )
    col_rows, _col_digest, col_extra = _run(
        backend_kind, tmp_path, "colpath", columnar=True
    )

    assert len(row_rows) == len(col_rows) == 16
    by_ref_row = {r.source_record_ref: r for r in row_rows}
    by_ref_col = {r.source_record_ref: r for r in col_rows}
    assert set(by_ref_row) == set(by_ref_col)
    for ref, a in by_ref_row.items():
        b = by_ref_col[ref]
        # ids are uuid5(source_id, ref) and each backend seeds its own source,
        # so id equality holds within a backend (the no-op test), not across.
        assert a.geometry_wkb_hex.upper() == b.geometry_wkb_hex.upper()
        assert a.attributes_json == b.attributes_json
        assert a.type_slug == b.type_slug

    # Relationships: same (parent, child) edge sets. Parent ids differ per
    # backend (each seeded its own grid cells), so compare via child ref ->
    # parent ref maps.
    def rel_by_child_ref(rows: Any, extra: dict[str, Any]) -> dict[str, str]:
        id_to_ref = {str(r.id): r.source_record_ref for r in rows}
        id_to_ref.update({str(c.id): c.source_record_ref for c in extra["cells"]})
        return {
            id_to_ref[c]: id_to_ref[p]
            for p, c in extra["rels"]
            if c in id_to_ref and p in id_to_ref
        }

    row_map = rel_by_child_ref(row_rows, row_extra)
    col_map = rel_by_child_ref(col_rows, col_extra)
    assert row_map == col_map
    assert len(row_map) == 16


def test_columnar_identical_reapply_is_noop(backend_kind: str, tmp_path: Path) -> None:
    rows, _digest, extra = _run(
        backend_kind, tmp_path, "noop", columnar=True, reapply=True
    )
    # sample_point is terminal and deliberately returns a compact applied
    # result; canonical ids and digest prove the no-op instead of reconstructing
    # one Python object per row.
    assert extra["applied"]["features"] == []
    assert extra["applied2"]["features"] == []
    assert extra["digest1"] == extra["digest2"]
    assert len(rows) == 16


def test_terminal_sample_points_skip_applied_row_reconstruction(
    backend_kind: str, tmp_path: Path
) -> None:
    """Indicators consume canonical tables, so terminal rows stay in DuckDB."""
    rows, _digest, extra = _run(backend_kind, tmp_path, "compact", columnar=True)
    assert len(rows) == 16
    assert dict(extra["applied"]) == {
        "features": [],
        "relationships": [],
        "grid_layers": {},
    }


def test_feature_apply_streams_multiple_arrow_batches(
    backend_kind: str, tmp_path: Path, monkeypatch: Any
) -> None:
    """A batch boundary must not alter canonical rows or relationships."""
    from ghsci.storage.duckdb import columnar_apply

    monkeypatch.setattr(columnar_apply, "_ARROW_WRITE_BATCH_ROWS", 5)
    rows, _digest, extra = _run(
        backend_kind, tmp_path, "streamed", columnar=True, reapply=True
    )
    assert len(rows) == 16
    assert len(extra["rels"]) == 16
    assert extra["digest1"] == extra["digest2"]


def test_columnar_changed_reapply_replaces_only_changed_identity(
    backend_kind: str, tmp_path: Path
) -> None:
    rows, _digest, extra = _run(
        backend_kind,
        tmp_path,
        "changed",
        columnar=True,
        reapply=True,
        change_first=True,
    )
    # The per-batch dependent retirement is scoped to the features the batch itself
    # retired: the full-sweep audit must find NOTHING left to retire.
    assert extra["audit_orphans"] == (0, 0)
    ids_after = {row.source_record_ref: str(row.id) for row in rows}
    changed_ref = extra["changed_ref"]

    assert ids_after[changed_ref] != extra["ids_before"][changed_ref]
    assert {
        ref: feature_id for ref, feature_id in ids_after.items() if ref != changed_ref
    } == {
        ref: feature_id
        for ref, feature_id in extra["ids_before"].items()
        if ref != changed_ref
    }


def test_columnar_relationship_cycle_check_stays_set_based(
    backend_kind: str, tmp_path: Path
) -> None:
    """The rare existing-parent fallback rejects a cycle without graph fetchall."""
    import numpy as np
    import shapely

    from ghsci.storage.ids import FeatureId

    with open_backend(backend_kind, tmp_path / "cycle") as b:
        backend = open_project(b).backend
        feature_type, source = _seed_sample_point_feature_type_and_source(backend)
        run_id = ingestion_run(backend)
        valid_from = datetime.now(UTC)
        a_id, b_id = FeatureId(uuid4()), FeatureId(uuid4())
        point_wkb = bytes(shapely.to_wkb(shapely.Point(0, 0), hex=False))
        point_hex = point_wkb.hex().upper()
        backend.apply_curated_write_batch(
            CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        id=feature_id,
                        feature_type_id=feature_type.id,
                        type_slug="sample_point",
                        source_id=source.id,
                        ingestion_run_id=run_id,
                        geometry_wkb_hex=point_hex,
                        source_record_ref=ref,
                        attributes_json={},
                        valid_from=valid_from,
                    )
                    for feature_id, ref in ((a_id, "a"), (b_id, "b"))
                ],
                relationships=[
                    RelationshipWrite(
                        parent_feature_id=a_id,
                        child_feature_id=b_id,
                        relationship_kind="spatial_containment",
                        derived_from_ingestion_run_id=run_id,
                        valid_from=valid_from,
                    )
                ],
            )
        )
        cycle = ColumnarCuratedBatch(
            features=ColumnarFeatures(
                ids=[a_id],
                geometry_wkb=[point_wkb],
                source_record_ref=["a"],
                attributes_json=[{}],
                feature_type_id=feature_type.id,
                type_slug="sample_point",
                source_id=source.id,
                ingestion_run_id=run_id,
                valid_from=valid_from,
            ),
            relationships=ColumnarRelationships(
                parent_ids=[b_id],
                child_idx=np.asarray([0], dtype=np.int64),
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run_id,
                valid_from=valid_from,
            ),
        )

        with pytest.raises(CycleDetectedError):
            backend.apply_curated_write_batch(cycle)


def test_columnar_relationship_cycle_check_pairs_each_edge(
    backend_kind: str, tmp_path: Path
) -> None:
    """A child that is an ancestor of ANOTHER edge's parent closes no cycle.

    The re-applied ``a`` already parents ``b``, so the check runs, and ``a``
    is an ancestor of ``b``. But ``b``'s edge goes to the new ``x``, and
    r -> a -> b -> x is a chain, not a cycle.
    """
    import numpy as np
    import shapely

    from ghsci.storage.ids import FeatureId

    with open_backend(backend_kind, tmp_path / "pairs") as b:
        backend = open_project(b).backend
        feature_type, source = _seed_sample_point_feature_type_and_source(backend)
        run_id = ingestion_run(backend)
        valid_from = datetime.now(UTC)
        r_id, a_id, b_id = FeatureId(uuid4()), FeatureId(uuid4()), FeatureId(uuid4())
        point_wkb = bytes(shapely.to_wkb(shapely.Point(0, 0), hex=False))
        backend.apply_curated_write_batch(
            CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        id=feature_id,
                        feature_type_id=feature_type.id,
                        type_slug="sample_point",
                        source_id=source.id,
                        ingestion_run_id=run_id,
                        geometry_wkb_hex=point_wkb.hex().upper(),
                        source_record_ref=ref,
                        attributes_json={},
                        valid_from=valid_from,
                    )
                    for feature_id, ref in ((r_id, "r"), (a_id, "a"), (b_id, "b"))
                ],
                relationships=[
                    RelationshipWrite(
                        parent_feature_id=a_id,
                        child_feature_id=b_id,
                        relationship_kind="spatial_containment",
                        derived_from_ingestion_run_id=run_id,
                        valid_from=valid_from,
                    )
                ],
            )
        )
        chain = ColumnarCuratedBatch(
            features=ColumnarFeatures(
                ids=[a_id, FeatureId(uuid4())],
                geometry_wkb=[point_wkb, point_wkb],
                source_record_ref=["a", "x"],
                attributes_json=[{}, {}],
                feature_type_id=feature_type.id,
                type_slug="sample_point",
                source_id=source.id,
                ingestion_run_id=run_id,
                valid_from=valid_from,
            ),
            relationships=ColumnarRelationships(
                parent_ids=[r_id, b_id],
                child_idx=np.asarray([0, 1], dtype=np.int64),
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run_id,
                valid_from=valid_from,
            ),
        )

        backend.apply_curated_write_batch(chain)


def test_copy_and_unnest_write_paths_agree(backend_kind: str, tmp_path: Path) -> None:
    """The two Postgres feature writers must store byte-identical rows.

    `COPY FROM` is not supported with row-level security, so the writer takes
    COPY as the table owner and the original `INSERT ... SELECT FROM unnest`
    under the restricted runtime role. Two paths mean two geometry encodings —
    `SRID=<srid>;<hex>` parsed by PostGIS's text input on one side,
    `ST_SetSRID(ST_GeomFromWKB(...))` on the other — and a divergence between
    them would be silent: both produce a valid geometry, just not necessarily
    the same one. This pins them together.
    """
    if backend_kind != "postgres":
        pytest.skip("both write paths and RLS are a Postgres-edition concern")
    owner_rows, _owner_digest, _ = _run(
        backend_kind, tmp_path, "ownerpath", columnar=True
    )
    rls_rows, _rls_digest, _ = _run(
        backend_kind, tmp_path, "rlspath", columnar=True, restricted=True
    )
    # Digests are not comparable here: `digest_current_features` returns a
    # per-project generation token, and these are two projects. The stored
    # column values are the thing that must agree, exactly as
    # `test_columnar_apply_matches_row_apply` compares them.
    by_ref_owner = {r.source_record_ref: r for r in owner_rows}
    by_ref_rls = {r.source_record_ref: r for r in rls_rows}
    assert set(by_ref_owner) == set(by_ref_rls)
    for ref, a in by_ref_owner.items():
        b = by_ref_rls[ref]
        assert a.geometry_wkb_hex.upper() == b.geometry_wkb_hex.upper(), ref
        assert a.attributes_json == b.attributes_json, ref
        assert a.type_slug == b.type_slug, ref


def _write_sample_points(
    backend_kind: str, root: Path, code: str, columnar: bool
) -> int:
    """Write one sample point under a network in ``code``, at the centre of the
    projection's area of use; return how many are stored."""
    import pyproj
    import shapely

    from ghsci.storage.ids import FeatureId

    area = pyproj.CRS.from_user_input(code).area_of_use
    assert area is not None
    x, y = pyproj.Transformer.from_crs("EPSG:4326", code, always_xy=True).transform(
        (area.west + area.east) / 2, (area.south + area.north) / 2
    )
    with open_backend(backend_kind, root) as b:
        backend = open_project(b).backend
        network_source = seed_source(
            backend,
            slot_name="osm_network",
            provider="OpenStreetMap",
            integration_role="osm",
            loader="NetworkLoader",
        )
        network_type = backend.feature_type.upsert_feature_type(
            type_slug="network", name="Network", geometry_family="polygon"
        )
        run_id = ingestion_run(backend)
        now = datetime.now(UTC)
        backend.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=network_type.id,
                    type_slug="network",
                    source_id=network_source.id,
                    ingestion_run_id=run_id,
                    geometry_wkb_hex=shapely.to_wkb(shapely.box(0, 0, 1, 1), hex=True),
                    source_record_ref="network",
                    attributes_json={"target_crs": code},
                    valid_from=now,
                )
            ]
        )
        ftype, source = _seed_sample_point_feature_type_and_source(backend)
        batch = ColumnarCuratedBatch(
            features=ColumnarFeatures(
                ids=[FeatureId(uuid4())],
                geometry_wkb=[bytes(shapely.to_wkb(shapely.Point(x, y)))],
                source_record_ref=["a"],
                attributes_json=[{}],
                feature_type_id=ftype.id,
                type_slug="sample_point",
                source_id=source.id,
                ingestion_run_id=run_id,
                valid_from=now,
            )
        )
        backend.apply_curated_write_batch(batch if columnar else batch.materialize())
        return len(
            backend.feature.list_current_features(feature_type_slug="sample_point")
        )


@pytest.mark.parametrize("columnar", [True, False], ids=["columnar", "rows"])
@pytest.mark.parametrize("code", ["EPSG:32628", "EPSG:5635", "EPSG:27700", "EPSG:2056"])
def test_sample_points_in_a_common_projection_are_written(
    backend_kind: str, tmp_path: Path, code: str, columnar: bool
) -> None:
    assert _write_sample_points(backend_kind, tmp_path, code, columnar) == 1


@pytest.mark.parametrize("columnar", [True, False], ids=["columnar", "rows"])
@pytest.mark.parametrize(
    ("kind", "code", "problem"),
    [
        ("duckdb", "EPSG:10306", "cannot read it"),
        ("duckdb", "EPSG:30729", r"11\.69 m"),
        # PostGIS reads EPSG:30729 as pyproj does.
        ("postgres", "EPSG:10306", "cannot read it"),
    ],
)
def test_sample_points_the_engine_would_misplace_are_refused(
    backend_kind: str,
    tmp_path: Path,
    kind: str,
    code: str,
    problem: str,
    columnar: bool,
) -> None:
    """The maps and downloads read these points with the engine's own PROJ. The codes
    are ones this DuckDB or PostGIS build was measured on: an upgrade may fix them."""
    from ghsci.storage._crs_agreement import StorageCrsMismatchError

    if backend_kind != kind:
        pytest.skip(f"measured on {kind}")
    with pytest.raises(StorageCrsMismatchError, match=f"{code}.*{problem}"):
        _write_sample_points(backend_kind, tmp_path, code, columnar)


def test_relationship_replay_preserves_order_and_rolls_back(
    backend_kind: str, tmp_path: Path
) -> None:
    """One loader transaction may contain several applies, including mixed replays."""
    from dataclasses import replace

    with open_backend(backend_kind, tmp_path) as b:
        project = open_project(b)
        backend = project.backend
        upstreams = {
            "region": _make_region_upstream(backend),
            "network": _make_network_upstream(backend, tmp_path),
            "raster_grid": _make_grid_upstream(backend),
        }
        ft, source = _seed_sample_point_feature_type_and_source(backend)
        batch = SamplePointLoader().derive_columnar(
            _ctx(tmp_path, project.project_id, source.id, ft.id), upstreams
        )
        assert isinstance(batch, ColumnarCuratedBatch)
        batch.materialize_applied_rows = True
        edges = batch.relationships
        assert edges is not None
        apply = backend.apply_curated_write_batch
        with backend.unit_of_work():
            original = apply(batch)["relationships"]
            parents = list(edges.parent_ids)
            cells = upstreams["raster_grid"].applied["features"]
            parents[1] = next(c.id for c in cells if str(c.id) != str(parents[1]))
            moved = replace(batch, relationships=replace(edges, parent_ids=parents))
            updated = apply(moved)["relationships"]
            assert [str(row.parent_feature_id) for row in updated] == list(
                map(str, parents)
            )
            assert [i for i, row in enumerate(updated) if row.id != original[i].id] == [
                1
            ]
            assert [row.id for row in apply(moved)["relationships"]] == [
                row.id for row in updated
            ]

        # A failed second apply rolls back the first, including its retirements.
        invalid = replace(edges, parent_ids=[*parents[:-1], uuid4()])
        with pytest.raises(ValueError, match="do not exist"), backend.unit_of_work():
            apply(batch)
            apply(replace(batch, relationships=invalid))
        assert [row.id for row in apply(moved)["relationships"]] == [
            row.id for row in updated
        ]
