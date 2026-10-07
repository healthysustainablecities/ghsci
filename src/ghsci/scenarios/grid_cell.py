"""Adding a population grid cell to a scenario.

A ``feature_add`` delta carries whatever ``attributes_json`` its caller put in it. For
a ``grid_cell`` that is a problem, because one of those attributes —
``analysis_region_overlap_fraction`` — is not an opinion, and every regional population
number is weighted by it. On a built grid it is the share of the cell's people that the
source pixels put inside the region; an added cell has no source pixels, so its share is
the geometric fact that remains: the fraction of its area inside the analysis region.
A caller that omitted it would make the aggregation raise; a caller that invented one
would silently move the city's population.

So the fraction is **derived here, from the geometry, and validated against anything the
caller supplied**, together with the other geometric attributes a built cell carries
(``analysis_region_area_fraction`` and ``area_km2``, which the neighbourhood densities
divide by). Then the cell, its fraction and its containment edge are written as
one atomic group — a cell that exists without its edge is invisible to every regional
aggregate, and an edge without its fraction makes them refuse to compute.

This deliberately does *not* live in ``ScenarioRepository``. Deriving a population-grid
boundary attribute inside generic storage would push project-specific spatial logic into
a component that has no business knowing what a grid cell is — and no principled way to
identify the analysis region in the first place, since the containment edge that would
point at it is exactly what we are in the middle of creating.

Scope note: the delta model is ``feature_add`` / ``feature_remove`` /
``observation_override`` / ``observation_remove`` / ``relationship_add`` /
``relationship_remove``. **There is no geometry-override delta**, so a scenario cannot
reshape an existing cell, and this module does not pretend otherwise. The other deltas
need nothing from us: overriding ``population_total`` or moving a containment edge flows
straight through, because both factors of the effective weight are resolved live at
compute time rather than baked into a stored row.
"""

from __future__ import annotations

from typing import Any

import shapely.wkb

from ghsci.indicators._weights import ANALYSIS_REGION_OVERLAP_ATTRIBUTE
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.roi._geometry import AnalysisRegionOverlap
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import FeatureId, ScenarioDeltaId, ScenarioId, new_row_id
from ghsci.storage.interfaces.scenario import ScenarioDelta

_FRACTION_AGREEMENT_TOL = 1e-6
"""How far a caller-supplied fraction may sit from the derived one before we call it a
disagreement rather than float noise."""


class GridCellScenarioService:
    """Writes ``grid_cell`` scenario deltas that are coverage-correct by construction."""

    def __init__(self, project_backend: Any) -> None:
        self._backend = project_backend

    def add_grid_cell(
        self,
        *,
        scenario_id: ScenarioId,
        payload: dict[str, Any],
    ) -> FeatureId:
        """Append a ``feature_add`` for a grid cell plus its containment edge.

        ``payload`` is the ``feature_add`` payload contract (``feature_type_id``,
        ``source_id``, ``ingestion_run_id``, ``geometry_wkb_hex``,
        ``source_record_ref``, optional ``attributes_json``). The overlap fraction is
        derived from ``geometry_wkb_hex`` against the scenario-effective analysis
        region and stamped into ``attributes_json``. A supplied fraction that disagrees
        with the geometry is rejected — never quietly trusted, and never quietly
        overwritten either.
        """
        region = self._analysis_region(scenario_id)
        cell_geom = shapely.wkb.loads(bytes.fromhex(payload["geometry_wkb_hex"]))
        (derived,), (area_km2,) = AnalysisRegionOverlap(
            shapely.wkb.loads(bytes.fromhex(region.geometry_wkb_hex))
        ).evaluate([cell_geom])

        attributes = dict(payload.get("attributes_json") or {})
        supplied = attributes.get(ANALYSIS_REGION_OVERLAP_ATTRIBUTE)
        if supplied is not None and abs(float(supplied) - derived) > (
            _FRACTION_AGREEMENT_TOL
        ):
            raise PreconditionFailedError(
                f"add_grid_cell: the supplied {ANALYSIS_REGION_OVERLAP_ATTRIBUTE} "
                f"({float(supplied)!r}) disagrees with the geometry, which puts "
                f"{derived!r} of this cell inside the analysis region. The fraction "
                "weights the cell's population in every regional aggregate, so it is "
                "derived from the geometry rather than taken on trust — either supply "
                "the correct value or omit it."
            )
        attributes[ANALYSIS_REGION_OVERLAP_ATTRIBUTE] = derived
        attributes["analysis_region_area_fraction"] = derived
        attributes["area_km2"] = area_km2

        cell_id = (
            FeatureId(payload["id"]) if "id" in payload else FeatureId(new_row_id())
        )
        feature_payload = {**payload, "id": str(cell_id), "attributes_json": attributes}

        # The cell and its containment edge are ONE change, so they go through ONE
        # transactional write. A cell with no edge is invisible to every regional
        # aggregate, so a half-written pair is not a smaller version of this change —
        # it is a different, wrong one. Two separate `add_delta` calls left exactly
        # that behind whenever the second failed.
        deltas = [
            ScenarioDelta(
                id=ScenarioDeltaId(new_row_id()),
                scenario_id=scenario_id,
                delta_kind="feature_add",
                target_feature_type_slug="grid_cell",
                target_feature_id=cell_id,
                payload_json=feature_payload,
                created_at=_now(),
            )
        ]
        if derived > 0.0:
            deltas.append(
                ScenarioDelta(
                    id=ScenarioDeltaId(new_row_id()),
                    scenario_id=scenario_id,
                    delta_kind="relationship_add",
                    target_feature_type_slug="grid_cell",
                    target_feature_id=cell_id,
                    payload_json={
                        "parent_feature_id": str(region.id),
                        "child_feature_id": str(cell_id),
                        "relationship_kind": "spatial_containment",
                    },
                    created_at=_now(),
                )
            )
        self._backend.scenario.add_deltas(scenario_id, deltas)
        return cell_id

    def _analysis_region(self, scenario_id: ScenarioId) -> Any:
        """The scenario-effective unbuffered analysis region.

        Resolved explicitly, under the overlay, because a scenario may have replaced
        it. The buffered acquisition polygon is a different feature with the same type
        slug, distinguished only by ``source_record_ref`` — picking the wrong one would
        make every boundary cell look fully inside."""
        regions = self._backend.feature.list_current_features(
            feature_type_slug="region", scenario_id=scenario_id
        )
        for region in regions:
            if region.source_record_ref == REGION_SOURCE_RECORD_REF:
                return region
        raise PreconditionFailedError(
            "add_grid_cell: the project has no unbuffered analysis region "
            f"({REGION_SOURCE_RECORD_REF!r}), so a cell's share of it cannot be "
            "derived. Run an apply before adding grid cells to a scenario."
        )


def _now() -> Any:
    from datetime import UTC, datetime

    return datetime.now(UTC)


__all__ = ["GridCellScenarioService"]
