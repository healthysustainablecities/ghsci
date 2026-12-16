"""The ingestion Filter phase — one mechanism, reused by every filterable layer.

Pipeline phase + Strategy: a loader's Build step produces a ``CuratedWriteBatch``;
the runner's Filter phase then drops features that fail the layer's configured
filters, cascading each dropped feature's observations and relationships. The one
concrete filter, ``ThresholdFilter``, keeps a feature iff an attribute meets a
minimum. A filterable layer stamps the value it filters on onto the feature's
``attributes_json`` during Build (open-space ``area_ha``, sample-point
``cell_population``), so this phase never needs per-layer code — it reads an attribute
and compares. The values of the grid's squares are in the batch's grid layers, and a
columnar batch shows a filter those as attributes too (``apply_filters_columnar``).

See ``05_DATA_PIPELINE.md`` "Build vs Filter": Build rejects the *invalid* (nodata /
NaN / empty geometry); Filter removes the *configured-out* (policy thresholds).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from ghsci.loaders.types import CuratedWriteBatch
from ghsci.settings.threshold import Threshold
from ghsci.storage.interfaces.feature import FeatureWrite


class FeatureFilter(Protocol):
    """A keep/drop decision for one produced feature. New kinds of filter are new
    implementations of this Protocol; the Filter phase never changes.

    The decision is a pure function of the feature's own ``attributes_json`` (no
    observation/relationship/batch context). A filter that needs cross-feature
    data (e.g. a sample-point origin gated on its grid cell's population) requires
    the loader to **stamp that value onto the feature during Build** so this
    attribute-only predicate can read it — see ``SamplePointLoader._CELL_POPULATION_ATTR``."""

    def keep(self, feature: FeatureWrite) -> bool: ...


type FilterIdentity = tuple[str, str, bool, float | None, str, bool]
"""Stable identity for a filter whose work may safely be performed early."""


@dataclass(frozen=True)
class ThresholdFilter:
    """Keep a feature iff ``attributes_json[attribute] >= threshold.value`` (when the
    threshold is enabled). ``round_value`` rounds before comparing (e.g. whole-person
    population counts). A feature that does not carry the attribute is kept or
    dropped per ``threshold.on_missing`` — the policy lives in the config object, so
    the filter is a thin reader with no per-layer decision baked in."""

    attribute: str
    threshold: Threshold
    round_value: bool = False

    def identity(self) -> FilterIdentity:
        """Return every value that can affect this filter's decision.

        The identity lets a vectorized loader prove that it already applied
        this *exact* policy. Unknown future filter implementations deliberately
        have no identity and therefore always run in the generic Filter phase.
        """
        return (
            "threshold_v1",
            self.attribute,
            self.threshold.enabled,
            self.threshold.value,
            self.threshold.on_missing,
            self.round_value,
        )

    def keep(self, feature: FeatureWrite) -> bool:
        t = self.threshold
        if not t.enabled or t.value is None:
            return True
        v = feature.attributes_json.get(self.attribute)
        if v is None:
            return t.on_missing == "keep"
        try:
            value = float(v)
        except (TypeError, ValueError):
            return True  # non-numeric stamp → no opinion, keep
        return (round(value) if self.round_value else value) >= t.value


def apply_filters(
    batch: CuratedWriteBatch, filters: Sequence[FeatureFilter]
) -> CuratedWriteBatch:
    """Drop features failing any filter, cascading their observations and
    relationships (linked by the in-batch ``FeatureWrite.id``). Returns the batch
    unchanged when nothing is filtered."""
    if not filters:
        return batch

    kept: list[FeatureWrite] = []
    dropped_ids: set[object] = set()
    for f in batch.features:
        if all(flt.keep(f) for flt in filters):
            kept.append(f)
        elif f.id is not None:
            dropped_ids.add(f.id)

    if len(kept) == len(batch.features):
        return batch

    observations = [o for o in batch.observations if o.feature_id not in dropped_ids]
    relationships = [
        r
        for r in batch.relationships
        if r.parent_feature_id not in dropped_ids
        and r.child_feature_id not in dropped_ids
    ]
    return batch.model_copy(
        update={
            "features": kept,
            "observations": observations,
            "relationships": relationships,
        }
    )


def preapplied_filter_identities(
    filters: Sequence[FeatureFilter],
) -> frozenset[FilterIdentity]:
    """Return identities only for filters with a trusted early-apply contract."""
    return frozenset(
        flt.identity() for flt in filters if isinstance(flt, ThresholdFilter)
    )


__all__ = [
    "FeatureFilter",
    "FilterIdentity",
    "ThresholdFilter",
    "apply_filters",
    "preapplied_filter_identities",
]
