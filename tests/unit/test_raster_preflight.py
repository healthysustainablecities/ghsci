from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
from affine import Affine
from rasterio.enums import MaskFlags
from rasterio.windows import Window
from shapely.geometry import Polygon, box

from ghsci.loaders.builtins._raster_preflight import (
    decoded_band_sha256,
    read_decoded_band,
    validate_authoritative_stac,
    validate_canonical_aoi,
    validate_raster_source,
)

pytestmark = pytest.mark.unit


def _source(*, band_count: int = 1, transform: Affine | None = None):
    return SimpleNamespace(
        count=band_count,
        crs="EPSG:3857",
        width=10,
        height=10,
        transform=transform or Affine(100, 0, 0, 0, -100, 1000),
        nodata=-200.0,
        nodatavals=(-200.0,) * band_count,
        mask_flag_enums=tuple([MaskFlags.nodata] for _ in range(band_count)),
        scales=(1.0,) * band_count,
        offsets=(0.0,) * band_count,
        block_shapes=((10, 10),) * band_count,
        dtypes=("float32",) * band_count,
    )


def test_band_is_validated_before_band_metadata_is_indexed() -> None:
    with pytest.raises(ValueError, match="band=2 is out of range"):
        validate_raster_source(_source(), band=2, source_path="test.tif")


def test_rotated_and_sheared_sources_are_rejected_in_phase_2() -> None:
    with pytest.raises(ValueError, match="rotated/sheared"):
        validate_raster_source(
            _source(transform=Affine(100, 1, 0, 0, -100, 1000)),
            band=1,
            source_path="test.tif",
        )


@pytest.mark.parametrize(
    "transform",
    [
        Affine(-100, 0, 1000, 0, -100, 1000),
        Affine(100, 0, 0, 0, 100, 0),
        Affine(0, 0, 0, 0, -100, 1000),
    ],
)
def test_unsupported_or_degenerate_axis_orientation_is_rejected(
    transform: Affine,
) -> None:
    with pytest.raises(ValueError, match="east-positive|degenerate"):
        validate_raster_source(
            _source(transform=transform), band=1, source_path="test.tif"
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [("scales", (float("inf"),)), ("offsets", (float("nan"),))],
)
def test_non_finite_decoding_metadata_is_rejected(
    field: str, value: tuple[float]
) -> None:
    source = _source()
    setattr(source, field, value)
    with pytest.raises(ValueError, match="non-finite scale/offset"):
        validate_raster_source(source, band=1, source_path="test.tif")


def test_antimeridian_crossing_is_rejected_explicitly() -> None:
    crossing = Polygon([(179, -1), (-179, -1), (-179, 1), (179, 1), (179, -1)])
    with pytest.raises(ValueError, match="antimeridian"):
        validate_canonical_aoi(crossing)


def test_aoi_near_antimeridian_without_crossing_is_valid() -> None:
    validate_canonical_aoi(box(178.0, -1.0, 179.9, 1.0))


@pytest.mark.parametrize(
    "geometry",
    [
        box(181.0, -1.0, 182.0, 1.0),
        box(1.0, 91.0, 2.0, 92.0),
    ],
)
def test_out_of_range_longitude_or_latitude_is_rejected(geometry: Polygon) -> None:
    with pytest.raises(ValueError, match="RFC 7946"):
        validate_canonical_aoi(geometry)


class _DecodedSource:
    count = 1
    crs = "EPSG:3857"
    height = 2
    width = 2
    transform = Affine(1, 0, 0, 0, -1, 2)
    nodata = None
    nodatavals = (None,)
    mask_flag_enums = ([MaskFlags.per_dataset],)
    scales = (1.0,)
    offsets = (0.0,)
    block_shapes = ((2, 2),)
    dtypes = ("float64",)
    name = "decoded.tif"

    def __init__(self, values: np.ndarray, mask: np.ndarray) -> None:
        self.values = values
        self.mask = mask

    def block_windows(self, band: int):
        assert band == 1
        return [((0, 0), Window(0, 0, 2, 2))]

    def read(self, band: int, *, window: Window, masked: bool = False):
        assert band == 1
        return self.values

    def read_masks(self, band: int, *, window: Window):
        assert band == 1
        return self.mask


def test_decoded_fingerprint_normalizes_invalid_sample_payloads() -> None:
    mask = np.array([[255, 0], [255, 255]], dtype=np.uint8)
    first = _DecodedSource(np.array([[1.0, -999.0], [3.0, 4.0]]), mask)
    second = _DecodedSource(np.array([[1.0, 12345.0], [3.0, 4.0]]), mask)

    assert decoded_band_sha256(
        first, band=1, source_content_sha256="a" * 64
    ) == decoded_band_sha256(second, band=1, source_content_sha256="b" * 64)


def test_decoded_fingerprint_is_independent_of_storage_tiling() -> None:
    values = np.array([[1.0, 2.0], [3.0, 4.0]])
    mask = np.full((2, 2), 255, dtype=np.uint8)
    striped = _DecodedSource(values, mask)
    tiled = _DecodedSource(values, mask)
    striped.block_shapes = ((1, 2),)
    tiled.block_shapes = ((2, 1),)
    assert decoded_band_sha256(
        striped, band=1, source_content_sha256="c" * 64
    ) == decoded_band_sha256(tiled, band=1, source_content_sha256="d" * 64)


def test_decoded_read_applies_mask_scale_offset_and_finite_rules() -> None:
    source = _DecodedSource(
        np.array([[2.0, 4.0], [np.inf, 8.0]]),
        np.array([[255, 0], [255, 255]], dtype=np.uint8),
    )
    profile = validate_raster_source(source, band=1, source_path="decoded.tif")
    profile = replace(profile, scale=0.5, offset=10.0)
    got = read_decoded_band(source, profile=profile, window=Window(0, 0, 2, 2))
    np.testing.assert_allclose(got[[0, 1], [0, 1]], [11.0, 14.0])
    assert np.isnan(got[0, 1])
    assert np.isnan(got[1, 0])


def test_authoritative_stac_is_validated_against_opened_raster() -> None:
    profile = validate_raster_source(_source(), band=1, source_path="test.tif")
    metadata = {
        "proj:code": "EPSG:3857",
        "proj:shape": [10, 10],
        "proj:transform": [100, 0, 0, 0, -100, 1000],
        "raster:bands": [{"nodata": -200.0}],
    }
    validation = validate_authoritative_stac(metadata, profile=profile)
    assert validation["status"] == "validated"
    assert validation["raster_metadata_version"] == "legacy-raster-bands"

    current = {
        **{key: value for key, value in metadata.items() if key != "raster:bands"},
        "bands": [
            {
                "data_type": "float32",
                "nodata": -200.0,
                "raster:scale": 1.0,
                "raster:offset": 0.0,
            }
        ],
    }
    assert (
        validate_authoritative_stac(current, profile=profile)["raster_metadata_version"]
        == "stac-1.1-bands"
    )

    with pytest.raises(ValueError, match="both legacy"):
        validate_authoritative_stac(
            {**current, "raster:bands": [{"nodata": -200.0}]},
            profile=profile,
        )

    with pytest.raises(ValueError, match="proj:shape disagrees"):
        validate_authoritative_stac(
            {**metadata, "proj:shape": [11, 10]}, profile=profile
        )
