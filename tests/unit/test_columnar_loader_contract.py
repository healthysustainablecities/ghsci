"""Safety contracts shared by metro-scale columnar loaders."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.columnar import ColumnarCuratedBatch, ColumnarFeatures
from ghsci.loaders.filters import (
    FeatureFilter,
    ThresholdFilter,
    preapplied_filter_identities,
)
from ghsci.loaders.runner import LoaderRunner
from ghsci.settings.threshold import Threshold


def _features(attributes: list[dict[str, Any]]) -> ColumnarFeatures:
    return ColumnarFeatures(
        ids=[uuid4() for _ in attributes],
        geometry_wkb=[b"wkb" for _ in attributes],
        source_record_ref=[f"feature-{i}" for i in range(len(attributes))],
        attributes_json=attributes,
        feature_type_id=uuid4(),
        type_slug="test",
        source_id=uuid4(),
        ingestion_run_id=uuid4(),
        valid_from=datetime.now(UTC),
    )


def test_columnar_features_reject_hex_or_mixed_geometry_encoding() -> None:
    with pytest.raises(TypeError, match="binary WKB bytes"):
        ColumnarFeatures(
            ids=[uuid4(), uuid4()],
            geometry_wkb=[b"binary", "hex"],  # type: ignore[list-item]
            source_record_ref=["one", "two"],
            attributes_json=[{}, {}],
            feature_type_id=uuid4(),
            type_slug="test",
            source_id=uuid4(),
            ingestion_run_id=uuid4(),
            valid_from=datetime.now(UTC),
        )


def test_filter_phase_runs_unknown_filter_after_known_preapplied_policy() -> None:
    threshold = ThresholdFilter(
        "population", Threshold(enabled=True, value=1.0), round_value=True
    )

    class KeepFlagFilter:
        def keep(self, feature: Any) -> bool:
            return bool(feature.attributes_json["keep"])

    class Loader:
        @classmethod
        def build_filters(cls, _params: dict[str, Any]) -> list[FeatureFilter]:
            return [threshold, KeepFlagFilter()]

    batch = ColumnarCuratedBatch(
        features=_features(
            [
                {"population": 5.0, "keep": True},
                {"population": 5.0, "keep": False},
            ]
        ),
        preapplied_filter_identities=preapplied_filter_identities([threshold]),
    )
    runner = object.__new__(LoaderRunner)
    result = runner._apply_filter_phase(  # noqa: SLF001
        Loader, SimpleNamespace(params={}), batch
    )

    assert isinstance(result, ColumnarCuratedBatch)
    assert result.features.source_record_ref == ["feature-0"]


def test_filter_phase_does_not_skip_changed_threshold_policy() -> None:
    applied = ThresholdFilter("population", Threshold(enabled=True, value=1.0))
    configured = ThresholdFilter("population", Threshold(enabled=True, value=10.0))

    class Loader:
        @classmethod
        def build_filters(cls, _params: dict[str, Any]) -> list[FeatureFilter]:
            return [configured]

    batch = ColumnarCuratedBatch(
        features=_features([{"population": 5.0}]),
        preapplied_filter_identities=preapplied_filter_identities([applied]),
    )
    runner = object.__new__(LoaderRunner)

    # Names the filter that did it, so the operator knows which knob to touch.
    with pytest.raises(
        ValueError, match=r"removed all 1 feature\(s\) — population >= 10.0"
    ):
        runner._apply_filter_phase(  # noqa: SLF001
            Loader, SimpleNamespace(params={}), batch
        )
