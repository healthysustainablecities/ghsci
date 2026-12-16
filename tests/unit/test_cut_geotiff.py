"""A GeoTIFF a full disk cut short is never kept.

GDAL writes a raster's last blocks and its index when the file closes, and rasterio
drops the error a full disk gives there: the build returns as if all were well. The
size limit on a child process stands for the full disk.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_CHILD = """
import resource, signal, sys
from pathlib import Path
import numpy as np
from ghsci.cache.artifacts import ArtifactCache
from ghsci.imagery.grid import Grid
from ghsci.imagery.legacy_grid import write_grid
from ghsci.loaders._artifact_cache import get_or_build

root, catalogued, share = Path(sys.argv[1]), sys.argv[2] == "catalog", float(sys.argv[3])
grid = Grid.covering("EPSG:32628", (440000, 3100000, 443000, 3103000), 50.0)
stack = np.random.default_rng(0).random((2, *grid.shape))
write_grid(root / "whole.tif", grid, stack)
limit = int((root / "whole.tif").stat().st_size * share)

def build(staging):
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, resource.RLIM_INFINITY))
    try:
        write_grid(staging / "cells.tif", grid, stack)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY,) * 2)
    print("the writer returned")

if catalogued:
    ArtifactCache(root / "catalog.sqlite").get_or_build(
        root / "kept", ["cells.tif"], build, artifact_key="k", artifact_kind="t",
        producer="t", producer_version="1", input_manifest={},
    )
else:
    get_or_build(root / "kept", ["cells.tif"], build)
"""


@pytest.mark.parametrize("route", ["catalog", "folder"])
@pytest.mark.parametrize(
    ("share", "kept"),
    [
        (0.5, False),  # blocks past the end of the file: reading them fails
        (0.95, False),  # no block in the index: it would read as an empty raster
        (1.0, True),
    ],
)
def test_a_cut_geotiff_is_not_kept(
    tmp_path: Path, route: str, share: float, kept: bool
) -> None:
    ran = subprocess.run(
        [sys.executable, "-c", _CHILD, str(tmp_path), route, str(share)],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert "the writer returned" in ran.stdout, ran.stderr
    assert bool(list((tmp_path / "kept").rglob("*.tif"))) is kept
    assert (ran.returncode == 0) is kept, ran.stderr
    assert kept or "cells.tif was cut short" in ran.stderr
