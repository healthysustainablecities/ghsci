"""A snapshot as one zip anybody can read, without the application or its server."""

from __future__ import annotations

import io
import json
import zipfile
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from ghsci.api.city_snapshots import snapshots_dir
from ghsci.api.errors import SnapshotUnusableError
from ghsci.api.snapshot_export import READS, export_snapshot, is_open_licence
from ghsci.loaders import loader_registry

pytestmark = pytest.mark.unit

ID = UUID("11111111-1111-4111-8111-111111111111")
PRIVATE = "https://agency.example/s3cret/feed.zip"


def _entry(role: str, **over: Any) -> dict[str, Any]:
    return {
        "role": role,
        "dataset": {"title": role, "license": "Unknown", "attribution": role},
        "completed_at": "2026-12-20T10:00:00+00:00",
        "sources": {},
        "parameters": {},
        "details": {},
        "files": [],
        "standardized_asset": None,
        **over,
    }


def _feed(title: str, licence: str) -> dict[str, Any]:
    return {
        "metadata": {"title": title, "license": licence, "attribution": title},
        "params": {"source_path": f"/srv/ghsci/uploads/{title}.zip", "url": PRIVATE},
    }


def _save(tmp_path: Path, **over: Any) -> tuple[Path, dict[str, bytes]]:
    """A snapshot in the store, and the bytes of its files by path."""
    artifacts = tmp_path / "artifacts" / "project"
    held = {
        "results/region.parquet": b"region",
        "inputs/osm/aaaaaaaa-città 50%.pbf": b"streets",
        "inputs/network/nodes.parquet": b"nodes",
        "inputs/landsat_hot_season/cells.tif": b"landsat",
        "inputs/urban_heat/lst_c.tif": b"heat",
        "inputs/gtfs/bbbbbbbb-open.zip": b"open timetable",
        "inputs/gtfs/cccccccc-closed.zip?api_key=hunter2": b"closed timetable",
    }
    hashes = {path: sha256(content).hexdigest() for path, content in held.items()}
    open_feed, closed_feed = list(hashes.values())[-2:]
    source = {"resolved_at": "2026-12-20T09:00:00+00:00", "metadata": {}}
    manifest: dict[str, Any] = {
        "id": str(ID),
        "label": "2026",
        "project": {"id": "p", "name": "Torino"},
        "saved_at": "2026-12-21T10:00:00+00:00",
        "results_at": "2026-12-20T12:00:00+00:00",
        "settings": {
            "config": {
                "target_year": 2026,
                "sources": {"gtfs": [_feed("Trams", "CC-BY-4.0")]},
            },
            "resolved_sources": {
                "gtfs": [_feed("Trams", "CC-BY-4.0"), _feed("Buses", "Ask the agency")]
            },
        },
        "results": {},
        "provenance": {
            "indicator_computation": {
                "results": {"food": {"code_version": "abc1234/1.0"}}
            },
            "data_preparation": {
                "inputs": [
                    _entry(
                        "osm",
                        dataset={
                            "title": "OpenStreetMap",
                            "license": "ODbL-1.0",
                            "attribution": "© OpenStreetMap contributors",
                        },
                        sources={
                            "": {
                                **source,
                                "content_sha256": "ab" * 32,
                                "source_uri": "https://osm.example/x.pbf?token=hunter2",
                                "metadata": {"extract_id": "x"},
                            }
                        },
                        parameters={"source_path": "/srv/ghsci/staging/x.pbf"},
                    ),
                    _entry("network"),
                    _entry("landsat_hot_season", sources=None),
                    _entry(
                        "urban_heat", sources=None, dataset={"title": "Heat inputs"}
                    ),
                    _entry(
                        "gtfs",
                        sources={
                            "upload:0": {**source, "content_sha256": open_feed},
                            "upload:1": {
                                **source,
                                "content_sha256": closed_feed,
                                "source_uri": PRIVATE,
                            },
                        },
                    ),
                ]
            },
        },
        "files": [
            {"path": path, "sha256": hashes[path], "size_bytes": len(content)}
            for path, content in held.items()
        ],
        "not_kept": [{"path": "inputs/network/edges.parquet", "sha256": "cd" * 32}],
        **over,
    }
    store = snapshots_dir(artifacts)
    (store / "sha256").mkdir(parents=True)
    for path, content in held.items():
        (store / "sha256" / hashes[path]).write_bytes(content)
    (store / f"{ID}.json").write_text(json.dumps(manifest))
    return artifacts, held


def _open(artifacts: Path) -> zipfile.ZipFile:
    name, chunks = export_snapshot(artifacts, ID)
    assert name == "Torino 2026.zip"
    return zipfile.ZipFile(io.BytesIO(b"".join(chunks)))


def _crate(bundle: zipfile.ZipFile) -> dict[str, dict[str, Any]]:
    graph = json.loads(bundle.read("ro-crate-metadata.json"))["@graph"]
    crate = {entity["@id"]: entity for entity in graph}
    assert len(crate) == len(graph)
    return crate


def test_the_files_come_out_as_they_were_kept(tmp_path: Path) -> None:
    artifacts, held = _save(tmp_path)
    bundle = _open(artifacts)
    assert bundle.testzip() is None
    assert set(bundle.namelist()) == {
        "README.md",
        "ro-crate-metadata.json",
        "snapshot.json",
        "results/region.parquet",
        "inputs/osm/aaaaaaaa-città 50_.pbf",
        "inputs/network/nodes.parquet",
        "inputs/landsat_hot_season/cells.tif",
        "inputs/urban_heat/lst_c.tif",
        "inputs/gtfs/bbbbbbbb-open.zip",
    }
    assert bundle.read("inputs/gtfs/bbbbbbbb-open.zip") == b"open timetable"
    assert b"".join(export_snapshot(artifacts, ID)[1]) == b"".join(
        export_snapshot(artifacts, ID)[1]
    )
    assert held["results/region.parquet"] == bundle.read("results/region.parquet")


def test_a_timetable_without_an_open_licence_is_listed_and_left_out(
    tmp_path: Path,
) -> None:
    artifacts, held = _save(tmp_path)
    bundle = _open(artifacts)
    [left_out] = [e for e in _crate(bundle).values() if e.get("localPath")]
    closed = held["inputs/gtfs/cccccccc-closed.zip?api_key=hunter2"]
    assert left_out["sha256"] == sha256(closed).hexdigest()
    assert left_out["localPath"] == "inputs/gtfs/cccccccc-closed.zip"
    assert "Buses" in bundle.read("README.md").decode()
    listed = json.loads(bundle.read("snapshot.json"))["files"]
    assert [f["path"] for f in listed if not f["included"]] == [left_out["localPath"]]


def test_a_timetable_the_record_says_nothing_of_is_left_out(tmp_path: Path) -> None:
    artifacts, _ = _save(tmp_path)
    [path] = snapshots_dir(artifacts).glob("*.json")
    manifest = json.loads(path.read_text())
    entries = manifest["provenance"]["data_preparation"]["inputs"]
    entries[:] = [entry for entry in entries if entry["role"] != "gtfs"]
    path.write_text(json.dumps(manifest))
    assert not [n for n in _open(artifacts).namelist() if n.startswith("inputs/gtfs")]


def test_nothing_of_the_server_or_a_private_link_leaves(tmp_path: Path) -> None:
    artifacts, _ = _save(tmp_path)
    bundle = _open(artifacts)
    said = "".join(
        bundle.read(name).decode()
        for name in ("README.md", "ro-crate-metadata.json", "snapshot.json")
    ) + "".join(bundle.namelist())
    for secret in ("/srv", "s3cret", "hunter2", str(tmp_path)):
        assert secret not in said


def test_the_crate_says_what_each_file_is_and_was_made_from(tmp_path: Path) -> None:
    artifacts, _ = _save(tmp_path)
    bundle = _open(artifacts)
    crate = _crate(bundle)
    assert crate["ro-crate-metadata.json"]["conformsTo"] == {
        "@id": "https://w3id.org/ro/crate/1.3"
    }
    root = crate["./"]
    assert root["datePublished"] == "2026-12-21"
    for part in root["hasPart"]:
        assert part["@id"] in crate
    region = crate["results/region.parquet"]
    assert region["sha256"] == sha256(b"region").hexdigest()
    assert region["contentSize"] == "6"
    # The network is worked out from the map.
    origin = crate["inputs/network/nodes.parquet"]["isBasedOn"]
    assert crate[origin["@id"]]["name"] == "OpenStreetMap"
    # Urban heat reads the Landsat layer, beside its own datasets.
    heat = crate["inputs/urban_heat/lst_c.tif"]["isBasedOn"]
    names = {crate[one["@id"]]["name"] for one in heat}
    assert names == {"Heat inputs", "landsat_hot_season"}
    licence = crate[origin["@id"]]["license"]["@id"]
    assert licence == "https://opendatacommons.org/licenses/odbl/1-0/"
    assert licence in crate
    action = crate[root["mentions"]["@id"]]
    kept = json.loads(bundle.read("snapshot.json"))
    assert kept["not_kept"][0]["path"] == "inputs/network/edges.parquet"
    assert {"@id": "results/region.parquet"} in action["result"]
    assert {"@id": "inputs/network/nodes.parquet"} in action["object"]
    assert crate[action["instrument"]["@id"]]["version"] == "abc1234/1.0"


def test_what_a_step_reads_is_what_its_loader_declares() -> None:
    for name in ("custom_areas", "greenness", "network", "open_space", "urban_heat"):
        import_module(f"ghsci.loaders.builtins.{name}")
    import_module("ghsci.loaders.builtins.heat_season")
    import_module("ghsci.loaders.builtins.hot_season")
    import_module("ghsci.loaders.builtins.ndvi_year")
    declared = {
        spec.integration_role: {*spec.upstream_loaders, *spec.optional_upstream_loaders}
        for _, spec in loader_registry.all_specs()
    }
    for role, reads in READS.items():
        assert reads == declared[role], role


def test_a_damaged_file_stops_the_export_before_it_starts(tmp_path: Path) -> None:
    artifacts, _ = _save(tmp_path)
    kept = sha256(b"region").hexdigest()
    (snapshots_dir(artifacts) / "sha256" / kept).write_bytes(b"other")
    with pytest.raises(SnapshotUnusableError, match="region"):
        export_snapshot(artifacts, ID)


@pytest.mark.parametrize(
    ("licence", "is_open"),
    [
        ("CC-BY-4.0", True),
        ("CC BY-SA 4.0", True),
        ("CC0-1.0", True),
        ("ODbL-1.0", True),
        ("https://creativecommons.org/licenses/by/4.0/", True),
        ("CC-BY-NC-4.0", False),
        ("CC-BY-ND-4.0", False),
        ("https://creativecommons.org/licenses/by-nc/4.0/", False),
        ("https://creativecommons.org.example/licenses/by/4.0/", False),
        ("Not stated: the feed carries no licence (see notes)", False),
        ("Public transit feed (see provider terms)", False),
        ("https://dati.comune.milano.it/licence", False),
        (None, False),
    ],
)
def test_only_a_known_open_licence_lets_a_file_out(
    licence: str | None, is_open: bool
) -> None:
    assert is_open_licence(licence) is is_open
