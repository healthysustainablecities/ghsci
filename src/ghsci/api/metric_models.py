"""The published metrics as the API sends them: with what a legend of a yes/no map
needs.

The fields live here and not on :mod:`ghsci.indicators.metrics`' models because that
module is part of every indicator's code identity: editing it recomputes every project.
The class names are kept, so the OpenAPI schema names do not change.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from ghsci.indicators import metrics


class PublishedGrain(metrics.PublishedGrain):
    """One grain of a published metric, named for a reader."""

    binary: bool
    """Every square holds 100 (yes) or 0 (no): a map of two classes."""
    binary_yes: str | None
    binary_no: str | None
    """What the two answers are called, in the reader's language; null where the
    metric has no words of its own."""
    shared_squares: bool
    """Measured on the heat method's grid (1 km squares, 100 m for small cities), so
    neighbouring map squares can share a value; ``basis_note`` says which grid."""


class PublishedMetric(metrics.PublishedMetric):
    """One portal metric: a family narrowed to its portal grains, plus its copy."""

    grains: list[PublishedGrain]  # type: ignore[assignment]
    """``grid_cell`` before ``region``; at least one is always present."""


class PublishedMetricsResponse(BaseModel):
    """Body of ``GET /api/v1/catalog/metrics``."""

    model_config = ConfigDict(frozen=True)

    items: list[PublishedMetric]


class ProjectMetric(PublishedMetric, metrics.ProjectMetric):
    """A published metric with one project's choice for it resolved
    (``indicators.display`` over the code default)."""


class ProjectMetricsResponse(BaseModel):
    """Body of ``GET /api/v1/projects/{project_id}/metrics``."""

    model_config = ConfigDict(frozen=True)

    items: list[ProjectMetric]
