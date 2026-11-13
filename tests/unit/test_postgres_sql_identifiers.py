"""The names the Postgres adapter puts in SQL text are checked whole.

A deployment's schema name is rendered into every migration unquoted, and the
tile reader names attributes after observation keys and indicator slugs. Each is
validated against ``^...$`` with ``re.match``, and ``$`` also matches before a
trailing newline, so ``"ghsci\\n"`` passed. The indicator slug was the one name
the DuckDB twin checked and this edition did not: ``sql.Identifier`` quotes it
for the server, but a ``%`` in it would still read as a placeholder to psycopg.
Nothing here opens a database; each guard has to refuse before one is reached.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg")  # the server extra

from ghsci.storage.ids import IndicatorResultSetId, ProjectId  # noqa: E402
from ghsci.storage.interfaces.feature import TileIndicator  # noqa: E402
from ghsci_server.storage_postgres._connection import (  # noqa: E402
    validate_schema_name,
)
from ghsci_server.storage_postgres.tile import PostgresTileReader  # noqa: E402

pytestmark = pytest.mark.unit

_NOT_ONE_NAME = ["ghsci\n", "ghsci_\n", "gh sci", "gh-sci", 'gh"sci', "gh%sci"]


class _NoDatabase:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"reached the database ({name}) before the guard")


def _reader() -> PostgresTileReader:
    return PostgresTileReader(_NoDatabase(), ProjectId(uuid4()))  # type: ignore[arg-type]


@pytest.mark.parametrize("name", _NOT_ONE_NAME)
def test_a_schema_name_is_one_whole_identifier(name: str) -> None:
    with pytest.raises(ValueError, match="invalid Postgres schema name"):
        validate_schema_name(name)


@pytest.mark.parametrize("name", _NOT_ONE_NAME)
def test_an_exported_attribute_is_one_whole_identifier(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(ValueError, match="invalid observation attribute"):
        _reader().export_layer_geoparquet(
            type_slug="grid_cell",
            output_path=tmp_path / "a.parquet",
            include_observation=name,
        )
    with pytest.raises(ValueError, match="invalid indicator slug"):
        _reader().export_layer_geoparquet(
            type_slug="grid_cell",
            output_path=tmp_path / "b.parquet",
            include_indicators=(name,),
        )
    with pytest.raises(ValueError, match="invalid feature attribute"):
        _reader().export_layer_geoparquet(
            type_slug="custom_area",
            output_path=tmp_path / "c.parquet",
            include_attributes=(name,),
        )


@pytest.mark.parametrize("name", _NOT_ONE_NAME)
def test_a_tile_indicator_slug_is_one_whole_identifier(name: str) -> None:
    with pytest.raises(ValueError, match="invalid indicator slug"):
        _reader().read_layer_tile(
            type_slug="grid_cell",
            z=10,
            x=0,
            y=0,
            pyramid_key="key",
            indicator=TileIndicator(IndicatorResultSetId(uuid4()), name, "mean"),
        )
