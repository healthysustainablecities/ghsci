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

    # NOTE: the former ``network_overrides`` / ``sample_points_overrides`` /
    # ``accessibility_overrides`` / ``poi_overrides`` / ``open_space_overrides``
    # dict knobs are all replaced by typed top-level ``ProjectConfig`` sections
    # (``street_network`` + the accessibility-pipeline sections ``sample_points``
    # / ``accessibility`` / ``poi`` / ``open_space``). ``ProjectSources`` now
    # carries only source *selections*, not loader processing knobs.
