"""A cell's square is the pixel its ``row`` and ``col`` name in the lattice."""

from __future__ import annotations

import pytest

from ghsci.spatial.lattice import Lattice, cell_square

pytestmark = pytest.mark.unit


def test_cell_square_follows_the_transform() -> None:
    lattice = Lattice("EPSG:32628", (100.0, 0.0, 456000.0, 0.0, -100.0, 3100300.0))
    assert cell_square(lattice, 2, 3) == (456300.0, 3100000.0, 456400.0, 3100100.0)
