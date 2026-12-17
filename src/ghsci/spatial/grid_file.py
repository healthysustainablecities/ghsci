"""The file of one grid layer (ADR 0028): a two-band GeoTIFF, band 1 the value (NaN
where there is none) and band 2 the state of each square."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import numpy as np
import rasterio
from rasterio.errors import RasterioIOError
from rasterio.transform import Affine

from ghsci._hashing import canonical_blob
from ghsci.spatial._publish import staged_file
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


def grid_digest(
    lattice: Lattice, ids: Sequence[UUID], rows: np.ndarray, cols: np.ndarray
) -> str:
    """Names a grid: its lattice, and each square's id, row and column. ``ids`` are
    sorted, and the arrays in their order."""
    # + 0.0: JSONB has no -0.0, so a stored lattice comes back without it.
    transform = [v + 0.0 for v in lattice.transform]
    digest = hashlib.sha256(canonical_blob(("grid", lattice.crs, transform, len(ids))))
    digest.update(b"".join(fid.bytes for fid in ids))
    digest.update(rows.astype("<i8").tobytes())
    digest.update(cols.astype("<i8").tobytes())
    return digest.hexdigest()


def layer_file(directory: Path, digest: str) -> Path:
    """Where the grid layer ``digest`` is kept under ``directory``."""
    return directory / f"{digest}.tif"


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
    """Publish the two bands at ``path``, or raise ``OSError`` and leave nothing."""
    digest = layer_digest("", value, state)
    _write(
        path,
        window,
        np.stack([value, state.astype("f8")]),
        predictor=3,
        check=lambda staged: read_grid_file(staged, "", digest),
    )


def write_mask_file(path: Path, window: GridWindow, inside: np.ndarray) -> None:
    """Publish one ``uint8`` band at ``path``, as ``write_grid_file`` does."""

    def check(staged: Path) -> None:
        with rasterio.open(staged) as src:
            if not np.array_equal(src.read(1), inside):
                raise OSError(f"{staged} does not hold the mask")

    _write(path, window, inside[None], predictor=1, check=check)


def _write(
    path: Path,
    window: GridWindow,
    bands: np.ndarray,
    *,
    predictor: int,
    check: Callable[[Path], object],
) -> None:
    """``check`` raises ``OSError`` when the staged file does not hold the bands."""
    a, b, c, d, e, f = window.lattice.transform
    height, width = window.shape
    with staged_file(path) as staged:
        with rasterio.open(
            staged,
            "w",
            driver="GTiff",
            width=width,
            height=height,
            count=len(bands),
            dtype=bands.dtype,
            crs=window.lattice.crs,
            transform=Affine(a, b, c + window.col0 * a, d, e, f + window.row0 * e),
            tiled=True,
            blockxsize=256,
            blockysize=256,
            compress="deflate",
            # a reader of the values does not unpack the states
            interleave="band",
            predictor=predictor,
        ) as dst:
            dst.write(bands)
        # GDAL writes when the dataset closes, and a full disk is then not an error.
        try:
            check(staged)
        except OSError as exc:
            raise OSError(f"{path} was not written whole: is the disk full?") from exc


def read_grid_file(
    path: Path, grid_digest: str, digest: str
) -> tuple[np.ndarray, np.ndarray]:
    """The value and the state of each square. Raises ``OSError`` when the file cannot
    be read or does not hold what ``layer_digest`` named: GDAL reads some cut files as
    empty."""
    try:
        with rasterio.open(path) as src:
            value, state = src.read(1), src.read(2).astype(np.uint8)
    except RasterioIOError as exc:
        raise OSError(f"{path} cannot be read") from exc
    if layer_digest(grid_digest, value, state) != digest:
        raise OSError(f"{path} does not hold the values it was written with")
    return value, state
