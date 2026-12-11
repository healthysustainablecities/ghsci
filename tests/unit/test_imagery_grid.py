from __future__ import annotations

import numpy as np

from ghsci.imagery.grid import Grid


def test_grid_centres_are_its_pixels_middles() -> None:
    x, y = Grid("EPSG:32631", 100.0, 500.0, 10.0, 3, 2).centres()
    np.testing.assert_array_equal(x, [[105.0, 115.0, 125.0], [105.0, 115.0, 125.0]])
    np.testing.assert_array_equal(y, [[495.0, 495.0, 495.0], [485.0, 485.0, 485.0]])
