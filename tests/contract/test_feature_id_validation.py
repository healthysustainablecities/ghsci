"""``validate_feature_ids_exist`` must behave identically on both sides of its
size threshold.

The guard picks between a parameterized ``IN (?, ?, ...)`` and an anti-join
against a registered Arrow relation, because the parameterized form costs one
bind and one returned row per id (29 400 of each on a Las-Palmas-scale
sample-point write) while the anti-join returns nothing on the happy path.

Two implementations of one predicate is exactly the shape that rots: the rest of
the suite never crosses the threshold (measured: 754 contract + integration
tests, largest batch 400), so without this module the anti-join branch ships
untested and a divergence between the two shows up as a write that silently
accepts a dangling feature_id.

Each test drives BOTH branches over the same rows by moving the threshold, and
asserts they agree.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.duckdb import _shared
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ConfigSnapshotId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.backends import open_backend, open_project

_NOW = datetime.now(UTC)
_POINT_WKB = "01010000000000000000000000000000000000000000"

# Enough rows to sit clearly above the production threshold, so the anti-join
# branch is genuinely exercised rather than incidentally skipped.
_N_FEATURES = 600


@pytest.fixture
def seeded_features(
    backend_kind: str, tmp_path: Path
) -> Iterator[tuple[Any, list[str]]]:
    """A project backend plus the ids of ``_N_FEATURES`` current features."""
    if backend_kind != "duckdb":
        # DuckDB only, and not an oversight. The subject here is
        # `ghsci.storage.duckdb._shared.validate_feature_ids_exist` — an adapter
        # internal reached through `repository._con` — rather than a port. Its
        # two branches exist because of DuckDB's bind cost; the Postgres adapter
        # has no such function to test, and its equivalent guarantee is a real
        # foreign key on `feature.ingestion_run_id`, asserted where that is.
        pytest.skip(
            "validate_feature_ids_exist is a DuckDB adapter internal, not a port"
        )
    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        ft = pb.feature_type.upsert_feature_type(
            type_slug="sample_point",
            name="Sample Point",
            geometry_family="point",
        )
        src = pb.source_catalog.register_or_get_source(
            slot_name="fkcheck",
            provider="synthetic",
            storage_type="vector",
            integration_role="custom",
            loader="fkcheck",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "synth",
                "attribution": "x",
                "license": "CC0-1.0",
                "citations": ["x"],
            },
        )
        run = pb.ingestion_run.start_ingestion_run(
            source_id=src.id,
            orchestrator="fkcheck",
            phase_run_id=RunId(uuid4()),
            transformation_step="derive",
            code_version="v1",
            idempotency_key=f"fkcheck_{uuid4()}",
            source_content_sha256=None,
            parameters_json={},
            config_snapshot_id=ConfigSnapshotId(uuid4()),
        )
        rows = pb.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=ft.id,
                    type_slug="sample_point",
                    source_id=src.id,
                    ingestion_run_id=run.id,
                    geometry_wkb_hex=_POINT_WKB,
                    source_record_ref=f"p_{i}",
                    valid_from=_NOW,
                )
                for i in range(_N_FEATURES)
            ]
        )
        yield pb, [str(r.id) for r in rows]


@pytest.fixture
def force_branch(request: pytest.FixtureRequest) -> Iterator[str]:
    """Pin ``validate_feature_ids_exist`` to one branch for the test.

    The threshold is module state, so it is restored afterwards — otherwise a
    leaked value would silently re-route every later test in the session.
    """
    branch: str = request.param
    original = _shared._ANTIJOIN_MIN_IDS
    # 0 forces every batch down the anti-join; an unreachable ceiling forces the
    # parameterized IN(...). The ceiling must clear the LARGEST batch any test
    # builds — `_N_FEATURES + 1` looked right but exactly equals the size of the
    # all-features-plus-one-bogus set, which sent that case down the anti-join
    # while claiming to cover IN(...).
    _shared._ANTIJOIN_MIN_IDS = 0 if branch == "antijoin" else 10**9
    try:
        yield branch
    finally:
        _shared._ANTIJOIN_MIN_IDS = original


@pytest.mark.contract
@pytest.mark.parametrize("force_branch", ["antijoin", "in_clause"], indirect=True)
def test_all_ids_present_does_not_raise(
    seeded_features: tuple[Any, list[str]], force_branch: str
) -> None:
    pb, ids = seeded_features
    _shared.validate_feature_ids_exist(pb.feature._con, set(ids), entity="t")


@pytest.mark.contract
@pytest.mark.parametrize("force_branch", ["antijoin", "in_clause"], indirect=True)
def test_unknown_id_raises_and_names_it(
    seeded_features: tuple[Any, list[str]], force_branch: str
) -> None:
    pb, ids = seeded_features
    bogus = str(uuid4())
    with pytest.raises(NotFoundError) as excinfo:
        _shared.validate_feature_ids_exist(
            pb.feature._con, set(ids) | {bogus}, entity="indicator_result"
        )
    # The operator needs the offending id, not just a count.
    assert bogus in str(excinfo.value)


@pytest.mark.contract
def test_both_branches_agree_on_the_same_rows(
    seeded_features: tuple[Any, list[str]],
) -> None:
    """The equivalence itself, rather than each branch in isolation: whatever one
    accepts or rejects, so must the other.

    ``unknown_feature_ids_error`` reports the missing COUNT plus one example
    (``next(iter(missing))``), so the example id is compared only for membership
    — which of the offenders gets named has always depended on set iteration
    order and is not part of the contract.
    """
    pb, ids = seeded_features
    con = pb.feature._con
    missing = {str(uuid4()) for _ in range(3)}
    original = _shared._ANTIJOIN_MIN_IDS

    def outcome(id_set: set[str], branch: str) -> tuple[int, bool] | None:
        """``(reported_count, names_a_real_offender)``, or None if accepted."""
        _shared._ANTIJOIN_MIN_IDS = 0 if branch == "antijoin" else 10**9
        try:
            _shared.validate_feature_ids_exist(con, id_set, entity="t")
            return None
        except NotFoundError as exc:
            text = str(exc)
            return len(missing & {m for m in missing if m in text}), any(
                m in text for m in missing
            )

    try:
        present = set(ids)
        assert outcome(present, "antijoin") is None
        assert outcome(present, "in_clause") is None

        with_missing = present | missing
        anti = outcome(with_missing, "antijoin")
        in_clause = outcome(with_missing, "in_clause")
        assert anti == in_clause, "branches disagree on a rejected batch"
        # Not two vacuous Nones: both really rejected and named an offender.
        assert anti is not None
        assert anti[1] is True
        # Both must also report the same number of offenders.
        for branch in ("antijoin", "in_clause"):
            _shared._ANTIJOIN_MIN_IDS = 0 if branch == "antijoin" else 10**9
            with pytest.raises(NotFoundError, match=r"3 unknown feature_id"):
                _shared.validate_feature_ids_exist(con, with_missing, entity="t")
    finally:
        _shared._ANTIJOIN_MIN_IDS = original


@pytest.mark.contract
def test_empty_id_set_is_a_noop(seeded_features: tuple[Any, list[str]]) -> None:
    pb, _ids = seeded_features
    _shared.validate_feature_ids_exist(pb.feature._con, set(), entity="t")
