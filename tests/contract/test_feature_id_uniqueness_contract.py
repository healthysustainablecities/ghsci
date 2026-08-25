"""Tier 3 — one row per ``curated.feature.id``, across the whole history.

The retire-and-reinsert model gives every feature VERSION its own row, and
id-keyed foreign keys (``feature_relationship``, ``observation``) point at one
of those rows. So an id may appear once in the table and never again — a
retired row still owns its id forever.

Loaders mint deterministic uuid5 ids (``feature_id_for``), which makes a first
insert reproducible but also makes id collisions possible on a re-apply: a
feature that was inserted deterministically, then CHANGED (retiring the
deterministic row and issuing a fresh uuid4), and then vanished from its source
(retiring that successor too) leaves the deterministic id owned by a retired
row while no current row exists for its identity tuple. The next apply that
sees the feature again is a "first insert" by identity, and reusing the
deterministic id would put two rows under it.

Observed on a real project (Rome, 442k sample points): the second re-apply
failed with ``feature_relationship: 204 referenced feature id(s) are not
current`` — the id-keyed endpoint check joined the retired twin of each
re-inserted point. Both write paths are pinned here because both mint ids.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.columnar import (
    ColumnarCuratedBatch,
    ColumnarFeatures,
    ColumnarRelationships,
)
from tests._support.backends import open_backend, open_project
from tests.contract.test_feature_observation_contract import (
    _POLY_WKB_HEX,
    _feature_write,
    _seed,
)
from tests.contract.test_sample_point_loader_contract import (
    _seed_sample_point_feature_type_and_source,
)

pytestmark = [pytest.mark.contract]

_POLY_WKB = bytes.fromhex(_POLY_WKB_HEX)
# POINT(0 0) — EPSG:4326 WKB, the minimum valid point geometry.
_POINT_WKB = bytes.fromhex("010100000000000000000000000000000000000000")


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _id_rows(backend: Any, feature_id: str) -> list[tuple[Any, ...]]:
    """Every row carrying ``feature_id``, as ``(id, is_current)``.

    Through the port rather than through ``feature._con``. The raw query pinned
    DuckDB's ``?`` placeholders and schema-qualified names into a file that is
    parametrised over backends — and it existed to prove there is never more than
    one row per id, which ``get`` can answer because it does not filter on
    currency and every backend keeps ids unique.
    """
    from uuid import UUID

    from ghsci.storage.errors import NotFoundError
    from ghsci.storage.ids import FeatureId

    try:
        row = backend.feature.get(FeatureId(UUID(str(feature_id))))
    except NotFoundError:
        return []
    return [(row.id, row.is_current)]


def _run_id(backend: Any) -> Any:
    """Each apply is its own ingestion run — orphan retirement deliberately
    spares rows written by the run currently applying.

    A REAL run, because feature.ingestion_run_id is a foreign key under a shared
    schema; DuckDB leaves it unenforced only for want of cross-schema keys."""
    from tests._support.backends import ingestion_run

    return ingestion_run(backend)


def _write(ftype: Any, src: Any, run: Any, ref: str, **update: Any) -> Any:
    write = _feature_write(ftype_id=ftype, src_id=src, run_id=run, record_ref=ref)
    deterministic = feature_id_for(ftype, src, ref)
    return write.model_copy(update={"id": deterministic, **update})


def _point_write(ftype: Any, src: Any, run: Any, ref: str, **update: Any) -> Any:
    """A ``sample_point`` write — the child side of the containment shape."""
    return _write(ftype, src, run, ref, **update).model_copy(
        update={
            "type_slug": "sample_point",
            "geometry_wkb_hex": _POINT_WKB.hex().upper(),
        }
    )


def test_row_path_never_reissues_an_id_a_retired_row_still_owns(
    project_backend: Any,
) -> None:
    ftype, src, _seed_run = _seed(project_backend)
    ref = "cell_1"
    deterministic = feature_id_for(ftype, src, ref)

    # 1. First apply: the deterministic id lands on a real row.
    project_backend.feature.bulk_insert_features(
        [_write(ftype, src, _run_id(project_backend), ref)]
    )
    assert [row[1] for row in _id_rows(project_backend, deterministic)] == [True]

    # 2. Content change: that row retires, its successor gets a fresh uuid4.
    project_backend.feature.bulk_insert_features(
        [
            _write(
                ftype,
                src,
                _run_id(project_backend),
                ref,
                attributes_json={"population_total": 7.0},
            )
        ]
    )
    # 3. The successor is retired too (the feature left its source).
    project_backend.feature.bulk_insert_features(
        [_write(ftype, src, _run_id(project_backend), "cell_2")]
    )
    assert [row[1] for row in _id_rows(project_backend, deterministic)] == [False]

    # 4. The feature reappears: a first insert by identity, but its
    #    deterministic id is not free.
    project_backend.feature.bulk_insert_features(
        [
            _write(ftype, src, _run_id(project_backend), ref),
            _write(ftype, src, _run_id(project_backend), "cell_2"),
        ]
    )

    rows = _id_rows(project_backend, deterministic)
    assert rows == [(rows[0][0], False)], (
        "the retired row must keep sole ownership of its id; a re-insert that "
        f"reuses it puts {len(rows)} rows under one id: {rows}"
    )


def _columnar_batch(
    ftype: Any, src: Any, run: Any, refs: list[str], attrs: dict[str, Any] | None = None
) -> ColumnarCuratedBatch:
    return ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=[feature_id_for(ftype, src, ref) for ref in refs],
            geometry_wkb=[_POLY_WKB] * len(refs),
            source_record_ref=list(refs),
            attributes_json=[dict(attrs or {}) for _ in refs],
            feature_type_id=ftype,
            type_slug="grid_cell",
            source_id=src,
            ingestion_run_id=run,
            valid_from=datetime.now(UTC),
        ),
        materialize_applied_rows=True,
    )


def test_columnar_path_never_reissues_an_id_a_retired_row_still_owns(
    project_backend: Any,
) -> None:
    ftype, src, _seed_run = _seed(project_backend)
    ref = "cell_1"
    deterministic = feature_id_for(ftype, src, ref)

    project_backend.apply_curated_write_batch(
        _columnar_batch(ftype, src, _run_id(project_backend), [ref])
    )
    project_backend.apply_curated_write_batch(
        _columnar_batch(
            ftype, src, _run_id(project_backend), [ref], {"population_total": 7.0}
        )
    )
    project_backend.apply_curated_write_batch(
        _columnar_batch(ftype, src, _run_id(project_backend), ["cell_2"])
    )
    assert [row[1] for row in _id_rows(project_backend, deterministic)] == [False]

    project_backend.apply_curated_write_batch(
        _columnar_batch(ftype, src, _run_id(project_backend), [ref, "cell_2"])
    )

    rows = _id_rows(project_backend, deterministic)
    assert rows == [(rows[0][0], False)], (
        f"columnar re-insert reused a retired row's id: {rows}"
    )


def test_relationship_apply_survives_a_feature_that_was_retired_and_returned(
    project_backend: Any,
) -> None:
    """The failure the invariant actually prevents: a child that once owned its
    deterministic id, lost it to a retired row, and comes back — with a
    relationship attached, as every sample-point apply has.

    Parent and child are separate feature types from separate sources, the
    real grid-cell/sample-point shape: a child-only batch must not orphan its
    own parents.
    """
    ftype, src, _seed_run = _seed(project_backend)
    child_ftype_row, child_src_row = _seed_sample_point_feature_type_and_source(
        project_backend
    )
    child_ftype, child_src = child_ftype_row.id, child_src_row.id
    parent_ref, child_ref = "cell_parent", "point_child"

    project_backend.feature.bulk_insert_features(
        [_write(ftype, src, _run_id(project_backend), parent_ref)]
    )
    project_backend.feature.bulk_insert_features(
        [_point_write(child_ftype, child_src, _run_id(project_backend), child_ref)]
    )
    project_backend.feature.bulk_insert_features(
        [
            _point_write(
                child_ftype,
                child_src,
                _run_id(project_backend),
                child_ref,
                attributes_json={"v": 1},
            )
        ]
    )
    # The child leaves its source: its current row retires, and the retired
    # deterministic row from the first apply keeps that id.
    project_backend.feature.bulk_insert_features(
        [_point_write(child_ftype, child_src, _run_id(project_backend), "point_other")]
    )

    # It returns, carrying a containment edge — the sample-point shape.
    parent_id = feature_id_for(ftype, src, parent_ref)
    batch = ColumnarCuratedBatch(
        features=ColumnarFeatures(
            ids=[feature_id_for(child_ftype, child_src, child_ref)],
            geometry_wkb=[_POINT_WKB],
            source_record_ref=[child_ref],
            attributes_json=[{}],
            feature_type_id=child_ftype,
            type_slug="sample_point",
            source_id=child_src,
            ingestion_run_id=_run_id(project_backend),
            valid_from=datetime.now(UTC),
        ),
        relationships=ColumnarRelationships(
            parent_ids=[parent_id],
            child_idx=np.asarray([0], dtype=np.int64),
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=_seed_run,
            valid_from=datetime.now(UTC),
        ),
        materialize_applied_rows=True,
    )

    # Before the fix this raised:
    #   feature_relationship: 1 referenced feature id(s) are not current
    applied = project_backend.apply_curated_write_batch(batch)
    assert len(applied["relationships"]) == 1
