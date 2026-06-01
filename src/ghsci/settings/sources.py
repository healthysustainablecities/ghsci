"""Source selections.

``SourceSelection`` is the uniform shape used in every slot of
``ProjectSources``. The three orthogonal concerns are kept distinct:
``loader`` (which loader handles the bytes), ``params`` (loader-specific
processing knobs), and ``metadata`` (citation/attribution/coverage that
reports read directly).

Resolution against ``catalog.dataset_preset`` happens in M1+ once the
preset registry lands; until then, ``SourceSelection`` validates only
the fields here. Custom selections (``preset is None``) must carry
``metadata`` with ``title``, ``attribution``, ``license``, and at least
one ``citations`` entry — enforced at the model level so YAML and form
validation both reject anonymous custom uploads.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator

from ghsci.settings.metadata import DatasetMetadata


class SourceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    loader: str
    preset: str | None = None
    params: dict[str, Any] = {}
    metadata: DatasetMetadata | None = None

    @model_validator(mode="after")
    def _custom_requires_metadata(self) -> SourceSelection:
        if self.preset is not None:
            return self
        meta = self.metadata
        missing = []
        if meta is None:
            missing = ["metadata"]
        else:
            if not meta.title:
                missing.append("metadata.title")
            if not meta.attribution:
                missing.append("metadata.attribution")
            if not meta.license:
                missing.append("metadata.license")
            if not meta.citations:
                missing.append("metadata.citations")
        if missing:
            raise ValueError(
                f"custom (non-preset) source requires non-empty {', '.join(missing)}"
            )
        return self


class ProjectSources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    population: SourceSelection
    osm: SourceSelection | None = None
    urban_region: SourceSelection | None = None
    gtfs: list[SourceSelection] = []
    custom_data: list[SourceSelection] = []

    network_overrides: dict[str, Any] = {}
    """Pass-through overrides for NetworkLoaderParams (forwarded by the
    resolver when sources.osm is set). Keys must be valid
    NetworkLoaderParams field names: ``intersection_tolerance_m``,
    ``apply_osmnx_simplify``, ``retain_all``, ``connection_threshold``,
    ``target_crs``, ``network_type``. Used for legacy-parity probes
    (e.g. ``{"intersection_tolerance_m": None}`` skips
    ``osmnx.consolidate_intersections`` — the legacy GHSCI v0 default,
    avoiding the rebuild_graph=True synthesized-edge issue that
    triggered the v2 network-edge-repair workaround in commit cc2200c)."""

    sample_points_overrides: dict[str, Any] = {}
    """Pass-through overrides for SamplePointLoaderParams (forwarded
    by the resolver when sources.osm is set). Keys must be valid
    SamplePointLoaderParams field names. Most operationally important:

    - ``clip_to_grid_cells``: ``True`` drops sample points that fall
      outside any grid_cell — required for legacy parity when paired
      with ``ProjectConfig.region_buffer_m``. The buffered network
      extends outside the urban polygon; without clipping, suburban
      sample points corrupt within-city z-scores.
    - ``interval_m``: sample-point spacing (default 30 m; legacy = 30).
    """

    accessibility_overrides: dict[str, Any] = {}
    """Pass-through overrides for AccessibilityLoaderParams (forwarded
    by the resolver when sources.osm is set). Keys must be valid
    AccessibilityLoaderParams field names. Most operationally important:

    - ``density_formula``: ``"network_buffer_sum"`` (v2 default, modern)
      computes Family-2 density as ``Σ(reachable_attribute) /
      (π · buffer_km²)``. ``"unique_cell_mean"`` (legacy GHSCI v0
      parity) computes it as ``mean(unique_reached_cells'
      pre-computed densities)``. The two formulas diverge by ~55%
      on Las Palmas — pick the one that matches the published-study
      methodology you're targeting.
    - ``accessibility_distance_m``: nearest-destination Dijkstra
      radius (default 1500 m).
    - ``density_buffer_m``: Family-2 buffer radius (default 1000 m;
      legacy default also 1000 m).
    """
