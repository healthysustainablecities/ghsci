import math

from ghsci.spatial.region.Region import Region


def test_region_serializable_dict_is_deterministic():
    region = Region.from_bounds((0.0, 0.0, 1.0, 1.0), "EPSG:4326", name="test-region")

    snapshot1 = region.to_serializable_dict()
    snapshot2 = region.to_serializable_dict()

    assert snapshot1 == snapshot2
    assert snapshot1["name"] == "test-region"
    assert snapshot1["crs"] == "EPSG:4326"
    assert snapshot1["bounds"] == [0.0, 0.0, 1.0, 1.0]
    assert snapshot1["centroid"] == [0.5, 0.5]
    assert math.isclose(snapshot1["area_sq_m"], snapshot2["area_sq_m"])


def test_region_serializable_dict_precision_controls_rounding():
    region = Region.from_bounds(
        (0.123456789, 0.987654321, 1.123456789, 1.987654321), "EPSG:4326"
    )

    snapshot = region.to_serializable_dict(precision=4)

    assert snapshot["bounds"] == [0.1235, 0.9877, 1.1235, 1.9877]
    assert snapshot["centroid"][0] == round(snapshot["centroid"][0], 4)
    assert snapshot["centroid"][1] == round(snapshot["centroid"][1], 4)
