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
import numpy as np, rasterio
from ghsci.cache.artifacts import ArtifactCache
from ghsci.imagery.grid import Grid
from ghsci.loaders._artifact_cache import get_or_build

root, catalogued, share = Path(sys.argv[1]), sys.argv[2] == "catalog", float(sys.argv[3])
grid = Grid.covering("EPSG:32628", (440000, 3100000, 443000, 3103000), 50.0)
stack = np.random.default_rng(0).random((2, *grid.shape))

def write(path):
    with rasterio.open(path, "w", **grid.profile(2, "float64", None)) as out:
        out.write(stack)

write(root / "whole.tif")
limit = int((root / "whole.tif").stat().st_size * share)

def build(staging):
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, resource.RLIM_INFINITY))
    try:
        write(staging / "cells.tif")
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


_TEMPORARY = """
import resource, signal, sys
from pathlib import Path
import numpy as np, rasterio
from rasterio.transform import from_origin
from ghsci.imagery import earth_engine_client, heat_ee
from ghsci.imagery.grid import Grid
from ghsci.imagery.legacy_grid import read_files
from ghsci.loaders.builtins._age_structure import age_groups, slot

root, step = Path(sys.argv[1]), sys.argv[2]
values = np.random.default_rng(0).random((60, 60)) + 1

def full_disk_at(limit):
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, resource.RLIM_INFINITY))

if step == "age_groups":
    national = root / "national.tif"
    with rasterio.open(
        national, "w", driver="GTiff", width=60, height=60, count=1, dtype="float32",
        crs="EPSG:4326", transform=from_origin(-15.5, 28.5, 0.01, 0.01),
        nodata=-99999.0, compress="deflate",
    ) as out:
        out.write(values.astype("float32"), 1)
    files = {member: national for member in slot("ESP", 2025, root)[2]}
    full_disk_at(int(national.stat().st_size * 0.9))
    people, _ = age_groups([files], (-15.5, 27.9, -14.9, 28.5))
    print("read people:", np.nansum(people))
else:
    class Image:
        def __getattr__(self, name):
            return lambda *args: self

    heat_ee.ee = type("ee", (), {"Image": Image()})
    heat_ee._footprint = lambda grid: None
    stack = np.stack([values, np.ones_like(values)])
    earth_engine_client.cells = lambda image, grid, names: stack
    grid = Grid.covering("EPSG:32628", (440000, 3100000, 443000, 3103000), 50.0)
    heat_ee._export({"lst": Image()}, {"cells": grid}, root)
    full_disk_at(int((root / "cells.tif").stat().st_size * 0.95))
    (root / "cells.tif").unlink()
    bands = heat_ee._export({"lst": Image()}, {"cells": grid}, root)
    print("read mask:", read_files(bands, {"cells": root / "cells.tif"})["lst"]["cells"][1].sum())
"""


@pytest.mark.parametrize("step", ["age_groups", "earth_engine_inputs"])
def test_a_cut_temporary_geotiff_is_not_read(tmp_path: Path, step: str) -> None:
    """Urban heat reads two files back that no cache ever sees."""
    ran = subprocess.run(
        [sys.executable, "-c", _TEMPORARY, str(tmp_path), step],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert "read " not in ran.stdout, ran.stdout
    assert "disk full?" in ran.stderr, ran.stderr
