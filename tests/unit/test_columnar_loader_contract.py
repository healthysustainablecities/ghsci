"""Safety contracts shared by metro-scale columnar loaders."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from ghsci.loaders.columnar import ColumnarFeatures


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
