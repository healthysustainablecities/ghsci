"""Where a snapshot finds the files a run read, once they have moved."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ghsci._hashing import sha256_file
from ghsci.api.city_snapshots import _input_files, _uploads, _Wanted
from ghsci.bundled_data import bundled_data_path

pytestmark = pytest.mark.unit

FEED = "las_palmas_gtfs_guaguas_20230222.zip"


def _files(entry: dict[str, Any]) -> list[_Wanted]:
    known = {
        "dataset": {"title": None},
        "ingestion_run_id": "r",
        "carried_over": False,
        "sources": {},
        "files": [],
        "standardized_asset": None,
        "stored": {},
        "artifacts": [],
    }
    return _input_files(
        {"inputs": [{**known, **entry}]},
        layer=lambda digest: None,
        payloads=lambda sha256: [],
        artifact_paths=lambda run: {},
    )


def test_an_upload_is_found_where_the_settings_name_it(tmp_path: Path) -> None:
    """The run read a copy that is gone, and an example's file is named by a locator."""
    own = tmp_path / "population.tif"
    own.touch()
    config = {
        "sources": {
            "population": {"params": {"source_path": str(own)}},
            "gtfs": [
                {"params": {"source_path": f"package://ghsci.loaders.data/{FEED}"}},
                {"params": {"source_path": "package://ghsci.loaders.data/no_more"}},
            ],
        }
    }
    assert _uploads(config, None) == [own, bundled_data_path(FEED)]


def test_the_extract_is_kept_when_the_city_cut_from_it_is_gone(tmp_path: Path) -> None:
    crop = tmp_path / "prepared.osm.pbf"
    crop.write_bytes(b"city")
    entry = {
        "role": "osm",
        "sources": {"": {"content_sha256": "ab" * 32, "source_uri": "x/y.osm.pbf"}},
        "standardized_asset": {
            "metadata_json": {
                "prepared_osm": {
                    "path": str(crop),
                    "content_sha256": sha256_file(crop),
                }
            }
        },
    }
    assert [w.sha256 for w in _files(entry)] == [sha256_file(crop)]
    crop.unlink()
    assert [w.sha256 for w in _files(entry)] == ["ab" * 32]


def test_an_input_nobody_took_the_hash_of_is_missing() -> None:
    [wanted] = _files({"role": "gtfs"})
    assert (wanted.found, wanted.required) == ([], True)


def test_a_layer_without_one_value_has_no_file_to_keep() -> None:
    """Infant mortality on a small island, say: the record's digest is empty."""
    entry = {
        "role": "urban_heat",
        "dataset": {"title": "Heat"},
        "carried_over": False,
        "ingestion_run_id": "r1",
        "sources": {},
        "files": [],
        "standardized_asset": None,
        "stored": {"grid_layer:imr": "", "grid_layer:lst_c": "ab12"},
        "artifacts": [],
    }
    assert [wanted.path for wanted in _files(entry)] == ["inputs/urban_heat/lst_c.tif"]
