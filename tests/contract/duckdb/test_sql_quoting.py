"""Names and paths that reach DuckDB SQL as text, quoted so a quote cannot break out.

DuckDB cannot bind a parameter in ``ATTACH`` or in an identifier position, so
those two are interpolated, and a single quote in the data directory (``ATTACH``)
or a double quote in a table name (``"schema"."table"``) ended the literal early.
Neither is reachable from a request: the directory is the deployment's and the
table names are the project database's own. What these pin is that the text is
quoted, not trusted. Plain DuckDB, no spatial extension: the copy moves rows, and
the identifier guard rejects before any query runs.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from ghsci.storage.duckdb._shared import quote_identifier
from ghsci.storage.duckdb.backend import copy_project_tables
from ghsci.storage.duckdb.tile import DuckdbTileReader

pytestmark = pytest.mark.contract


def _source(directory: Path, table: str) -> Path:
    directory.mkdir(parents=True)
    path = directory / "project.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA curated")
    con.execute("CREATE TABLE curated.kept (id INTEGER)")
    con.execute("INSERT INTO curated.kept VALUES (1), (2)")
    con.execute(f"CREATE TABLE curated.{quote_identifier(table)} (id INTEGER)")
    con.execute(f"INSERT INTO curated.{quote_identifier(table)} VALUES (3)")
    con.close()
    return path


def _fresh() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA curated")
    con.execute("CREATE TABLE curated.kept (id INTEGER)")
    return con


def test_a_quote_in_the_data_directory_does_not_break_the_copy(tmp_path: Path) -> None:
    source = _source(tmp_path / "o'brien's data", "runtime")
    con = _fresh()
    copy_project_tables(con, source)
    assert con.execute("SELECT count(*) FROM curated.kept").fetchone() == (2,)
    assert con.execute("SELECT id FROM curated.runtime").fetchall() == [(3,)]


def test_a_quote_in_a_table_name_is_quoted_not_trusted(tmp_path: Path) -> None:
    """The recreated bookkeeping table keeps its exact name."""
    source = _source(tmp_path / "data", 'we"ird')
    con = _fresh()
    copy_project_tables(con, source)
    assert con.execute('SELECT id FROM curated."we""ird"').fetchall() == [(3,)]


@pytest.mark.parametrize("name", ["population_total\n", "a b", "a'", 'a"', "A"])
def test_an_interpolated_attribute_is_one_whole_identifier(name: str) -> None:
    """``$`` matches before a trailing newline, so ``^...$`` with ``match``
    let ``"population_total\\n"`` through as a column name."""
    reader = DuckdbTileReader(duckdb.connect())
    with pytest.raises(ValueError, match="invalid observation attribute"):
        reader._layer_projection("grid_cell", name, ())  # noqa: SLF001
    with pytest.raises(ValueError, match="invalid indicator slug"):
        reader._layer_projection("grid_cell", None, (name,))  # noqa: SLF001
