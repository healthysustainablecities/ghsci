"""The file of one grid layer (ADR 0028): a two-band GeoTIFF, band 1 the value (NaN
where there is none) and band 2 the state of each square."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import numpy as np
import rasterio
from rasterio.transform import Affine

from ghsci.spatial._publish import durable_replace
from ghsci.spatial.lattice import Lattice
from ghsci.storage.interfaces.observation import QualityFlag

GRID_FORMAT_VERSION = 1

# State 0 is "no record".
STATE_OF: dict[QualityFlag, int] = {
    "ok": 1,
    "null": 2,
    "low_coverage": 3,
    "imputed": 4,
    "interpolated": 5,
    "suspect": 6,
}


@dataclass(frozen=True)
class GridWindow:
    """The squares a file covers: ``shape`` (rows, cols) from ``(row0, col0)``."""

    lattice: Lattice
    row0: int
    col0: int
    shape: tuple[int, int]


def layer_digest(grid_digest: str, value: np.ndarray, state: np.ndarray) -> str:
    """Names the content, never the file's bytes. Every NaN is hashed as one NaN."""
    value = np.where(np.isnan(value), np.nan, value).astype("<f8")
    state = state.astype("u1")
    head = f"{GRID_FORMAT_VERSION}|{grid_digest}|{value.shape}|"
    digest = hashlib.sha256(head.encode())
    digest.update(np.ascontiguousarray(value).tobytes())
    digest.update(np.ascontiguousarray(state).tobytes())
    return digest.hexdigest()


def write_grid_file(
    path: Path, window: GridWindow, value: np.ndarray, state: np.ndarray
) -> None:
    a, b, c, d, e, f = window.lattice.transform
    staged = path.with_name(f".{uuid4().hex}-{path.name}.tmp")
    height, width = window.shape
    try:
        with rasterio.open(
            staged,
            "w",
            driver="GTiff",
            width=width,
            height=height,
            count=2,
            dtype="float64",
            crs=window.lattice.crs,
            transform=Affine(a, b, c + window.col0 * a, d, e, f + window.row0 * e),
            tiled=True,
            blockxsize=256,
            blockysize=256,
            compress="deflate",
            predictor=3,
        ) as dst:
            dst.write(value, 1)
            dst.write(state.astype("f8"), 2)
        durable_replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def read_grid_file(path: Path) -> tuple[np.ndarray, np.ndarray]:
    with rasterio.open(path) as src:
        return src.read(1), src.read(2).astype(np.uint8)
