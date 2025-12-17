from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

from ghsci.api.models import RunIndicatorRequest
from ghsci.api.services.indicator_cache_keys import build_indicator_cache_key
from ghsci.spatial.indicators.registry import (
    get_indicator_schema,
    resolve_indicator_order,
)


@dataclass(frozen=True)
class PlannedTask:
    indicator_id: str
    spec: Dict[str, Any]  # {"parameters": ..., "layers": ...}
    prerequisites: List[str]
    cache_key: str


@dataclass(frozen=True)
class IndicatorRunPlan:
    requested_indicator_id: str
    order: List[str]
    tasks: Dict[str, PlannedTask]


def plan_run(
    requested_indicator_id: str,
    request: RunIndicatorRequest,
    *,
    context: Dict[str, Any],
) -> IndicatorRunPlan:
    """
    Build a deterministic execution plan for a requested indicator including its prerequisites.

    Output is purely informational: no DB writes, no enqueue.
    """
    order = resolve_indicator_order([requested_indicator_id])
    prereq_specs = request.prerequisites or {}

    tasks: Dict[str, PlannedTask] = {}
    for iid in order:
        schema = get_indicator_schema(iid)
        prereqs = list(schema.prerequisites or [])

        if iid == requested_indicator_id:
            spec = {
                "parameters": request.parameters or {},
                "layers": request.layers or {},
            }
        else:
            if iid not in prereq_specs:
                raise ValueError(f"Missing prerequisite spec for '{iid}'")
            s = prereq_specs[iid]
            spec = {
                "parameters": s.parameters or {},
                "layers": s.layers or {},
            }

        cache_key = build_indicator_cache_key(iid, spec=spec, context=context)
        tasks[iid] = PlannedTask(
            indicator_id=iid,
            spec=spec,
            prerequisites=prereqs,
            cache_key=cache_key,
        )

    return IndicatorRunPlan(
        requested_indicator_id=requested_indicator_id,
        order=order,
        tasks=tasks,
    )
