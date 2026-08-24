"""The narrow lineage reads must stay byte-equivalent to the full-row reads.

``_input_resolver``'s aggregation-pushdown path fetches relationships and weight
observations *only* to feed the indicator fingerprint (and, for relationships,
the child->parent grouping map). It uses ``list_relationship_lineage_by_kind`` /
``list_current_observation_lineage``, which project a handful of columns instead
of validating a full Pydantic row per record.

That is only safe while the projection yields exactly the same rows as the wide
read. If the two ever diverge — a predicate edited on one and not the other — the
fingerprint silently changes, and every cached indicator result is either wrongly
reused or wrongly recomputed. This test is the guard.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators._input_fingerprint import (
    _relationship_lineage_tuple,
    _row_lineage_tuple,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.testing.synthetic import seed_synthetic_city
from tests._support.backends import open_backend


@pytest.fixture
def seeded_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    """A synthetic city — real containment edges and real observations, so the
    projections are compared against non-empty row sets. ``small`` keeps this a
    Tier-3-speed test; the equivalence is scale-independent."""
    with open_backend(backend_kind, tmp_path) as backend:
        pb = backend.open_project_backend(ProjectId(uuid4()))
        pb.indicator_catalog.sync(indicator_registry.to_manifest())
        seed_synthetic_city(
            pb, scale="small", config_snapshot_id=ConfigSnapshotId(uuid4())
        )
        yield pb


@pytest.mark.contract
def test_relationship_lineage_projection_matches_wide_read(
    seeded_backend: Any,
) -> None:
    pb = seeded_backend
    for child_type_slug in ("sample_point", "grid_cell", ""):
        wide = pb.feature_relationship.list_relationships_by_kind(
            relationship_kind="spatial_containment",
            child_type_slug=child_type_slug,
            scenario_id=None,
        )
        narrow = pb.feature_relationship.list_relationship_lineage_by_kind(
            relationship_kind="spatial_containment",
            child_type_slug=child_type_slug,
        )
        assert sorted(_relationship_lineage_tuple(r) for r in wide) == sorted(
            _relationship_lineage_tuple(r) for r in narrow
        ), f"fingerprint contribution diverged for child_type_slug={child_type_slug!r}"
        # The resolver also groups on the endpoints and filters on the parent.
        assert sorted(
            (str(r.parent_feature_id), str(r.child_feature_id)) for r in wide
        ) == sorted(
            (str(r.parent_feature_id), str(r.child_feature_id)) for r in narrow
        ), f"endpoint pairs diverged for child_type_slug={child_type_slug!r}"


@pytest.mark.contract
def test_observation_lineage_projection_matches_wide_read(
    seeded_backend: Any,
) -> None:
    pb = seeded_backend
    wide = pb.observation.list_current_observations(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
        scenario_id=None,
    )
    narrow = pb.observation.list_current_observation_lineage(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
    )
    assert wide, "fixture produced no observations; the check would be vacuous"
    assert sorted(_row_lineage_tuple(r) for r in wide) == sorted(
        _row_lineage_tuple(r) for r in narrow
    )
