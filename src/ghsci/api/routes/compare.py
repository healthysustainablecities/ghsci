"""``/api/v1/projects/{id}/indicators/compare`` — scenario comparison.

Per ``19_POPULATION_VERTICAL_SLICE.md`` claim 19 + M5_ACCEPTANCE.md
(deferred-to-M6): the comparison surface wraps
``serving.indicator_result_compare_v`` (built in M4 slice 6) so the
SvelteKit frontend can render baseline-vs-scenario maps without
hand-rolling SQL.

Slice 6 ships the read endpoint; the materializer that emits
PMTiles for the same view is M11 territory (frontend buildout).
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.pagination import PageEnvelope
from ghsci.storage.ids import ProjectId, ScenarioId
from ghsci.storage.interfaces.serving import ServingComparisonRow

compare_router = APIRouter(prefix="/api/v1/projects", tags=["compare"])


class CompareRow(BaseModel):
    """One row of the comparison response — baseline + scenario
    values for the same ``(feature_id, indicator_slug)``."""

    model_config = ConfigDict(extra="forbid")

    feature_id: UUID
    indicator_slug: str
    baseline_value_numeric: float | None
    scenario_value_numeric: float | None
    baseline_value_json: dict[str, Any] | list[Any] | None
    scenario_value_json: dict[str, Any] | list[Any] | None
    delta_numeric: float | None
    scenario_id: UUID

    @classmethod
    def from_row(cls, row: ServingComparisonRow) -> CompareRow:
        return cls(
            feature_id=row.feature_id,
            indicator_slug=row.indicator_slug,
            baseline_value_numeric=row.baseline_value_numeric,
            scenario_value_numeric=row.scenario_value_numeric,
            baseline_value_json=row.baseline_value_json,
            scenario_value_json=row.scenario_value_json,
            delta_numeric=row.delta_numeric,
            scenario_id=row.scenario_id,
        )


@compare_router.get("/{project_id}/indicators/compare", status_code=status.HTTP_200_OK)
def compare_indicator(
    project_id: UUID,
    request: Request,
    indicator_slug: Annotated[str, Query(min_length=1)],
    scenario_id: Annotated[UUID, Query()],
    limit: int = Query(default=500, ge=1, le=2000),
) -> PageEnvelope[CompareRow]:
    """Return baseline-vs-scenario rows for one indicator + one
    scenario in this project.

    Both ``indicator_slug`` and ``scenario_id`` are required: the
    serving view's primary key is ``(scenario_id, indicator_slug,
    feature_id)``, and forcing both at the API surface keeps page
    sizes bounded.

    A 404 fires when the project doesn't exist; an empty page
    means the scenario+indicator pair has no joined rows yet (e.g.
    the scenario hasn't been applied)."""
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    # 404 guard: open_project_backend creates the per-project DB
    # on demand without consulting the global ``projects`` table,
    # so an unknown project_id would otherwise return a 200 with an
    # empty page. Force the existence check via project_config.
    backend.project_config.get_project(pid)
    project_backend: Any = backend.open_project_backend(pid)

    rows = project_backend.serving.list_indicator_compare(
        indicator_slug=indicator_slug,
        scenario_id=ScenarioId(scenario_id),
        limit=limit,
    )
    return PageEnvelope[CompareRow](
        items=[CompareRow.from_row(r) for r in rows],
        next_page_token=None,
    )
