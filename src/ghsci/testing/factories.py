"""Pydantic factory functions for tests.

Each factory returns a typed canonical-state object that kernel and
contract tests consume. The factories deliberately avoid touching the
DB, the network, or any I/O — kernel tests must run in ≤ 100 ms each.

In M0 the factories raise `NotImplementedError` because the underlying
canonical types (`Feature`, `Observation`, `IndicatorResultSet`,
`FeatureRelationship`, `Scenario`) ship in later milestones. Tests
written against this surface in M0 use the canary tests; real tests
fill in as the types arrive (M1 ships `ProjectConfig`/snapshot types;
M2 ships repository result types; M3+ ship canonical schema).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    # Forward-declared imports — these modules ship in later milestones.
    # Imported under TYPE_CHECKING so M0 imports cleanly.
    pass


def make_feature(
    *,
    feature_type: str,
    n: int = 1,
    **overrides: Any,
) -> list[Any]:
    """Construct ``n`` feature rows of type ``feature_type``.

    Returns a list of `Feature` Pydantic models suitable as kernel input
    or as the ``features`` payload of a `CuratedWriteBatch`.
    """
    raise NotImplementedError(
        "make_feature ships in M3 (canonical Feature type lands with "
        "the project DB migration set). Until then, kernel tests should "
        "fabricate Feature instances directly from the M3 module."
    )


def make_observation(
    *,
    attribute_key: str,
    feature_type: str | None = None,
    n: int = 1,
    **overrides: Any,
) -> list[Any]:
    """Construct ``n`` observation rows for ``attribute_key``."""
    raise NotImplementedError(
        "make_observation ships in M3 (canonical Observation type "
        "lands with the project DB migration set)."
    )


def make_indicator_result_set(
    *,
    indicator_slug: str,
    scenario_id: Any | None = None,
    **overrides: Any,
) -> Any:
    """Construct an `IndicatorResultSet` Pydantic model."""
    raise NotImplementedError(
        "make_indicator_result_set ships in M3 (IndicatorResultSet "
        "lands with the indicator-catalog migration)."
    )


def make_feature_relationship(
    *,
    parent_id: Any,
    child_id: Any,
    relationship_kind: str = "spatial_containment",
    **overrides: Any,
) -> Any:
    """Construct a `FeatureRelationship` Pydantic model.

    ``relationship_kind`` is one of the v1 closed enum:
    ``spatial_containment``, ``network_proximity``, ``euclidean_proximity``.
    """
    raise NotImplementedError(
        "make_feature_relationship ships in M3 (FeatureRelationship "
        "lands with the relationships migration)."
    )


def make_scenario(
    *,
    project_id: Any,
    name: str,
    parent_chain: list[Any] | None = None,
    deltas: list[Any] | None = None,
    **overrides: Any,
) -> Any:
    """Construct a `Scenario` Pydantic model with optional parent chain."""
    raise NotImplementedError(
        "make_scenario ships in M3 (catalog.scenario migration) and is "
        "exercised by the test_scenario_repository_contract suite in M4."
    )
