"""Project indicator catalog read model shared by HTTP projections."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ghsci.indicators import indicator_registry
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.metrics import indicator_outputs
from ghsci.indicators.planner import catalog_execution_order
from ghsci.settings import StreetNetworkConfig
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.indicator_catalog import IndicatorDefinitionRow
from ghsci.storage.interfaces.project_config import ProjectConfigRepository
from ghsci.workflow.publication import current_publication


class IndicatorListItem(BaseModel):
    """One catalog indicator + its computed status for this project.

    Carries the indicator's ``parameters_schema`` (JSON Schema from its Pydantic
    parameter model) so the web UI can render a per-indicator config form. The
    catalog is a single unified set — the legacy/modern method choice is a
    *parameter* on each slug, not a separate ``__legacy`` twin. The current
    per-project override/disabled *values* are NOT here — the UI reads those from
    its own project draft (``config.indicators``)."""

    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str
    description: str | None = None
    category: str | None = None
    result_grain: str
    computation_kind: str
    value_type: str
    unit: str | None
    aggregation_method: str | None = None
    """How this slug's values coarsen upward (see the decorator field docs).
    ``weighted_mean`` = overview tile blocks are population-weighted — the
    legend note keys on this."""
    execution_order: int
    """This indicator's position in the run (topological) order — producers before
    the composites/rollups that consume them. The UI sorts by this so the displayed
    order matches the order indicators actually compute in."""
    parameters_schema: dict[str, Any] = Field(
        default_factory=dict,
        json_schema_extra={"default": {}},
    )
    """JSON Schema (2020-12) of the indicator's parameter model — empty ``{}``
    for indicators that take no parameters. The UI generates a config form from
    this; an override is validated during data preparation."""
    computed: bool
    result_set_id: UUID | None = None
    completed_at: datetime | None = None
    network_mode: str | None = None


class IndicatorListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[IndicatorListItem]
    indicators_total: int
    """How many indicators the catalog holds as a reader counts them: ``items`` has
    one row per output (``metrics.indicator_outputs``)."""
    indicators_computed: int
    """How many of those have a result at any output."""
    ingested: bool
    """Whether the project has a successful ingest to compute against."""
    network_mode: str
    """The travel-mode dimension the computed statuses were looked up for
    (the last successful ingest's ``street_network.profile``; before any
    ingest, the draft's profile — or the config default — fresh data preparation
    would use)."""
    methodology: str | None = None
    """The methodology the last successful ingest was built with; None before
    any ingest. Two projects' results compare only under the same one."""


def _draft_profile_or_default(draft: dict[str, object] | None) -> str:
    """The travel-mode profile fresh data preparation would use: the saved draft's
    ``street_network.profile`` when present and a registered profile (the
    draft is permissive partial JSON — validate before trusting), else the
    ``StreetNetworkConfig`` default."""
    from typing import get_args

    from ghsci.domain import NetworkProfile

    section = (draft or {}).get("street_network")
    profile = section.get("profile") if isinstance(section, dict) else None
    if isinstance(profile, str) and profile in get_args(NetworkProfile):
        return profile
    return StreetNetworkConfig().profile


_definitions: tuple[list[IndicatorSpec], list[IndicatorDefinitionRow]] | None = None


def _active_definitions() -> list[IndicatorDefinitionRow]:
    """The active catalog definitions, projected once per registry content: the
    projection (a JSON schema per indicator, the manifest hash) costs ~18 ms and
    every workspace poll asks. Compared by identity, so a registration is seen."""
    global _definitions  # noqa: PLW0603
    specs = indicator_registry.all_specs()
    cached = _definitions
    if (
        cached is None
        or len(cached[0]) != len(specs)
        or any(a is not b for a, b in zip(cached[0], specs, strict=True))
    ):
        cached = _definitions = (
            specs,
            [
                definition
                for definition in indicator_registry.to_manifest().definitions
                if definition.status == "active"
            ],
        )
    return cached[1]


def build_indicator_list(
    *,
    project_id: ProjectId,
    repo: ProjectConfigRepository,
    control_plane: Any,
    project_backend_factory: Callable[[], ProjectBackend] | None,
) -> IndicatorListResponse:
    """Build the catalog/status projection in one result-set query.

    ``project_backend_factory=None`` means an ingest subprocess owns the project DB. The
    registry remains readable, while computed flags deliberately stay unknown/
    false until a coherent serving view can be read again.
    """
    repo.get_project(project_id)

    built_snapshot_id: str | None = None
    published = current_publication(
        control_plane.phase_output,
        control_plane.workflow,
        str(project_id),
        "data_preparation",
    )
    if published is not None:
        built_snapshot_id = published.workflow.config_snapshot_id

    ingested = built_snapshot_id is not None
    network_mode: str
    methodology: str | None = None
    if built_snapshot_id is not None:
        snapshot = repo.get_snapshot(ConfigSnapshotId(UUID(built_snapshot_id)))
        config = project_config_from_stored_json(snapshot.config_json)
        network_mode = config.street_network.profile
        methodology = config.methodology
    else:
        network_mode = _draft_profile_or_default(repo.get_draft(project_id))

    definitions = _active_definitions()
    execution_rank = {
        slug: index for index, slug in enumerate(catalog_execution_order())
    }

    result_sets: dict[str, Any] = {}
    if ingested and project_backend_factory is not None:
        project_backend = project_backend_factory()
        current = project_backend.indicator_result.current_succeeded_sets_by_slug(
            network_mode=network_mode,
            scenario_id=None,
        )
        # One on the grid whose layer cannot be read is not computed.
        result_sets = {
            s.indicator_slug: s
            for s in project_backend.grid_layers.readable(current.values())
        }

    items = []
    for definition in definitions:
        result_set = result_sets.get(definition.slug)
        items.append(
            IndicatorListItem(
                slug=definition.slug,
                name=definition.name,
                description=definition.description,
                category=definition.category,
                result_grain=definition.result_grain,
                computation_kind=definition.computation_kind,
                value_type=definition.value_type,
                unit=definition.unit,
                aggregation_method=definition.aggregation_method,
                execution_order=execution_rank.get(
                    definition.slug, len(execution_rank)
                ),
                parameters_schema=definition.parameters_json,
                computed=result_set is not None,
                result_set_id=result_set.id if result_set is not None else None,
                completed_at=(
                    result_set.completed_at if result_set is not None else None
                ),
                network_mode=(
                    result_set.network_mode if result_set is not None else None
                ),
            )
        )

    return IndicatorListResponse(
        items=items,
        indicators_total=len(indicator_outputs(item.slug for item in items)),
        indicators_computed=len(
            indicator_outputs(item.slug for item in items if item.computed)
        ),
        ingested=ingested,
        network_mode=network_mode,
        methodology=methodology,
    )


__all__ = [
    "IndicatorListItem",
    "IndicatorListResponse",
    "build_indicator_list",
]
