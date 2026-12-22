"""The digest of a grid: its squares and its lattice, not the order they come in."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ghsci.spatial.lattice import Lattice
from ghsci.storage import grid_layers
from ghsci.storage.grid_layers import GridLayers

LATTICE = Lattice("EPSG:3035", (100.0, 0.0, 4_500_000.0, 0.0, -100.0, 2_100_000.0))
A, B, C = UUID(int=7), UUID(int=2**127 + 1), UUID(int=2**64)
CELLS = {A: (-9, 7), B: (-9, 8), C: (-7, 7)}


def _digest(cells: dict[UUID, tuple[int, int]], lattice: Lattice = LATTICE) -> str:
    """The digest ``record_grid`` stores for ``cells``."""
    stored: list[Any] = []

    def listed(*, feature_type_slug: str, attribute_key: str) -> dict[UUID, int]:
        at = ("row", "col").index(attribute_key)
        return {fid: place[at] for fid, place in cells.items()}

    records: Any = SimpleNamespace(
        grid=lambda: None, put_grid=stored.append, delete_inputs=lambda: None
    )
    feature: Any = SimpleNamespace(list_current_feature_attribute=listed)
    GridLayers(records, feature, None).record_grid(lattice)
    digest: str = stored[0].grid_digest
    return digest


def test_the_order_of_the_squares_does_not_count() -> None:
    assert _digest(dict(reversed(CELLS.items()))) == _digest(CELLS)


@pytest.mark.parametrize(
    "cells",
    [
        {**CELLS, A: (-8, 7)},
        {**CELLS, A: (-9, 6)},
        {A: CELLS[B], B: CELLS[A], C: CELLS[C]},
        {UUID(int=8): CELLS[A], B: CELLS[B], C: CELLS[C]},
        {A: CELLS[A], B: CELLS[B]},
    ],
    ids=["row", "col", "swapped", "id", "fewer"],
)
def test_another_square_is_another_grid(cells: Any) -> None:
    assert _digest(cells) != _digest(CELLS)


@pytest.mark.parametrize(
    "lattice",
    [
        LATTICE._replace(crs="EPSG:3857"),
        LATTICE._replace(transform=(100.0, 0.0, 4_500_000.5, 0.0, -100.0, 2_100_000.0)),
    ],
    ids=["crs", "origin"],
)
def test_another_lattice_is_another_grid(lattice: Lattice) -> None:
    assert _digest(CELLS, lattice) != _digest(CELLS)


def test_squares_at_one_place_or_without_one_are_refused() -> None:
    for place in ((-9, 7), (-9, None)):
        cells: Any = {**CELLS, B: place}
        with pytest.raises(ValueError, match="row and column"):
            _digest(cells)


def test_the_kept_grids_are_bounded_by_their_squares() -> None:
    """The least recently read goes first, and a grid over the bound stays alone."""
    kept = grid_layers._Indexes(max_squares=5)

    def index(name: str, squares: int) -> Any:
        found: Any = SimpleNamespace(digest=name, ids=[UUID(int=0)] * squares)
        return found

    kept.put(index("a", 2))
    kept.put(index("b", 2))
    assert kept.get("a") is not None
    kept.put(index("c", 2))
    assert [kept.get(n) is not None for n in "abc"] == [True, False, True]
    kept.put(index("large", 9))
    assert [kept.get(n) is not None for n in ("a", "c", "large")] == [
        False,
        False,
        True,
    ]
