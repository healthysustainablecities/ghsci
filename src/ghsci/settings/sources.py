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
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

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
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    population: SourceSelection
    osm: SourceSelection
    """Mandatory. OSM powers the network → POI / open-space → accessibility chain
    (44 of 45 indicators need it), so a project cannot be applied without it. There
    is no population-only mode. Required exactly like ``population``; enforced
    structurally at ``ProjectConfig`` construction (apply-time validation)."""
    gtfs: list[SourceSelection] = []
    custom_data: list[SourceSelection] = []

    # NOTE: the former ``network_overrides`` dict is replaced by the typed
    # ``ProjectConfig.street_network`` section (travel-mode profile + topology).
    # ``sample_points``/``accessibility``/``poi``/``open_space`` are still dict
    # knobs below pending their own typed-section conversion (fast-follow).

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

    poi_overrides: dict[str, Any] = {}
    """Pass-through overrides for PoiLoaderParams (forwarded by the
    resolver). Keys must be valid PoiLoaderParams field names. This is the
    per-project seam for **redefining which POIs count** without editing
    packaged taxonomies or code:

    - ``layer2_overlay_path``: path to a YAML overlay that adds/replaces
      destination categories (id-keyed merge over the packaged WHO base).
      The declarative ``MatchExpression`` rule grammar (``tag_eq``/``tag_in``/
      ``tag_present``/``tag_matches``/``and``/``or``/``not``/``select_preset``).
    - ``who_destinations_path``: replace the packaged base taxonomy outright.
    - ``id_presets_dir``: vendored ``openstreetmap/id-tagging-schema`` presets
      for ``select_preset`` rules.

    Overlay files are fingerprinted (``source_fingerprint``), so a re-apply
    re-derives POIs whenever the overlay changes."""

    open_space_overrides: dict[str, Any] = {}
    """Pass-through overrides for OpenSpaceLoaderParams (forwarded by the
    resolver). Keys must be valid OpenSpaceLoaderParams field names. This is
    the per-project seam for **redefining public open space** without editing
    packaged cascades or code:

    - ``overlay_path``: YAML overlay over the base cascade — per-kind,
      per-stage rules (inclusion / hard-exclusion / public-access OA-RA-XA /
      water-subtraction / linear-filter / attributes / clustering).
    - ``base_taxonomy``: ``"v2"`` (modern, default) or ``"legacy_v0"`` (parity).

    The overlay is fingerprinted, so a re-apply re-derives open space whenever
    the definition changes."""
