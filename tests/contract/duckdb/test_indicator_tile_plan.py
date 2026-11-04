"""The DuckDB native indicator tile joins its values by hash, never blockwise.

With the reporting-scope test inside the LEFT JOIN's ON clause, DuckDB planned
the value join as a blockwise nested loop: 650 ms for one native tile of a
20k-cell grid, against 6–23 ms hashed. The scope is now applied to the value,
not the join; this pins the plan shape so it cannot drift back.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests._support.backends import open_backend, open_project
from tests.contract.test_indicator_tile_contract import _seed_city

pytestmark = pytest.mark.contract


@pytest.fixture
def project_backend(tmp_path: Path) -> Iterator[Any]:
    with open_backend("duckdb", tmp_path) as backend:
        yield open_project(backend).backend


class _Recording:
    """Delegates to the tile reader's connection, keeping the last statement."""

    def __init__(self, con: Any) -> None:
        self._con = con
        self.last: tuple[str, list[Any]] | None = None

    def execute(self, sql: str, params: list[Any] | None = None) -> Any:
        if "ST_AsMVT" in sql:
            self.last = (sql, list(params or []))
        return self._con.execute(sql, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._con, name)


def test_a_native_indicator_tile_hashes_its_value_join(project_backend: Any) -> None:
    _, key, plain, _, _ = _seed_city(project_backend)
    tiles = project_backend.feature._tiles  # noqa: SLF001 - the plan is the subject
    recording = _Recording(tiles._con)  # noqa: SLF001
    tiles._con = recording  # noqa: SLF001
    project_backend.feature.read_layer_tile(
        type_slug="grid_cell",
        z=12,
        x=2047,
        y=2047,
        include_observation="population_total",
        pyramid_key=key,
        indicator=plain,
    )
    assert recording.last is not None
    sql, params = recording.last
    plan = "\n".join(
        str(row[1])
        for row in recording._con.execute(  # noqa: SLF001
            "EXPLAIN (FORMAT JSON) " + sql, params
        ).fetchall()
    )
    assert "BLOCKWISE_NL_JOIN" not in plan, plan
    assert "HASH_JOIN" in plan, plan
