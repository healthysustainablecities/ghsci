import hashlib
import struct
from uuid import UUID

import numpy as np
import pytest
import rasterio

from ghsci.spatial import grid_file
from ghsci.spatial.grid_file import (
    GridWindow,
    grid_digest,
    layer_digest,
    read_grid_file,
    write_grid_file,
)
from ghsci.spatial.lattice import Lattice

WINDOW = GridWindow(
    Lattice("EPSG:3035", (100.0, 0.0, 4_500_000.0, 0.0, -100.0, 2_100_000.0)),
    row0=-31179,
    col0=7,
    shape=(300, 270),
)


def _arrays() -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(1)
    value = rng.normal(size=WINDOW.shape) * 1e6
    value.flat[:4] = [0.1 + 0.2, -0.0, 5e-324, 1.7e308]
    state = np.ones(WINDOW.shape, dtype=np.uint8)
    third = value.size // 3
    state.flat[:third] = 2
    state.flat[third : 2 * third] = 0
    value.flat[4 : 2 * third] = np.nan
    return value, state


def test_values_and_states_come_back_bit_for_bit(tmp_path):
    value, state = _arrays()
    path = tmp_path / "a.tif"
    write_grid_file(path, WINDOW, value, state)
    v, s = read_grid_file(path, "g", layer_digest("g", value, state))
    assert v.dtype == np.float64 and s.dtype == np.uint8
    assert v.tobytes() == value.tobytes()
    assert s.tolist() == state.tolist()


def test_the_file_is_what_the_design_says(tmp_path):
    value, state = _arrays()
    path = tmp_path / "a.tif"
    write_grid_file(path, WINDOW, value, state)
    with rasterio.open(path) as src:
        assert (src.count, set(src.dtypes), src.block_shapes[0]) == (
            2,
            {"float64"},
            (256, 256),
        )
        assert src.compression.name == "deflate" and src.overviews(1) == []
        assert src.interleaving.name == "band"
        assert src.tags(ns="IMAGE_STRUCTURE")["PREDICTOR"] == "3"
        assert src.crs.to_epsg() == 3035
        assert src.transform @ (0, 0) == (
            4_500_000.0 + 7 * 100,
            2_100_000.0 + 31179 * 100,
        )


def test_the_digest_names_the_content():
    v, s = _arrays()
    v2, s2 = v.copy(), s.copy()
    v2[-1, -1] += 1
    s2[-1, -1] = 3
    d = layer_digest("g", v, s)
    assert len(d) == 64
    assert d == layer_digest("g", v.copy(), s.copy())
    assert (
        len(
            {
                d,
                layer_digest("h", v, s),
                layer_digest("g", v2, s),
                layer_digest("g", v, s2),
            }
        )
        == 4
    )


def test_the_digest_names_the_shape():
    v, s = _arrays()
    turned = layer_digest("g", v.reshape(270, 300), s.reshape(270, 300))
    assert turned != layer_digest("g", v, s)


def test_a_nan_of_other_bits_gives_the_same_digest():
    v, s = _arrays()
    other = v.copy()
    other.view(np.uint64)[np.isnan(other)] = 0x7FF8000000000123
    assert layer_digest("g", v, s) == layer_digest("g", other, s)


def test_a_failed_write_leaves_nothing(tmp_path, monkeypatch):
    def fail(source, destination):
        raise OSError("disk")

    monkeypatch.setattr(grid_file, "durable_replace", fail)
    value, state = _arrays()
    with pytest.raises(OSError):
        write_grid_file(tmp_path / "a.tif", WINDOW, value, state)
    assert list(tmp_path.iterdir()) == []


def test_the_grid_digest_hashes_the_squares_as_fixed_bytes():
    """The same on every machine: the bytes are written out here."""
    ids = [UUID(int=1), UUID(int=2**127)]
    digest = grid_digest(WINDOW.lattice, ids, np.array([-3, 4]), np.array([5, 6]))
    squares = ids[0].bytes + ids[1].bytes + struct.pack("<4q", -3, 4, 5, 6)
    head = b'["grid","EPSG:3035",[100.0,0.0,4500000.0,0.0,-100.0,2100000.0],2]'
    assert digest == hashlib.sha256(head + squares).hexdigest()
