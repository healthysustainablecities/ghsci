"""What a result records about its rules and its software, and how a run's
lineage names its datasets."""

from __future__ import annotations

import json
from dataclasses import fields, replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from openlineage.client.serde import Serde

from ghsci import _code_identity
from ghsci.indicators.methodology import (
    MethodologyPolicy,
    aligned_rules,
    methodology_identity,
    policy_sha256,
    resolve_methodology,
)
from ghsci.orchestration import lineage
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId

pytestmark = pytest.mark.unit

_RULES = len(fields(MethodologyPolicy)) - 1  # every field but ``version``


# ---- methodology identity ----------------------------------------------------


def test_every_methodology_has_a_policy_digest_legacy_v0_included() -> None:
    digests = {
        version: policy_sha256(resolve_methodology(version))
        for version in ("legacy_v0", "v1", "legacy_v4_16")
    }
    assert len(set(digests.values())) == 3
    for version, digest in digests.items():
        assert len(digest) == 64
        assert methodology_identity(resolve_methodology(version))["policy_sha256"] == (
            digest
        )


def test_one_rule_moves_the_digest_and_not_the_label() -> None:
    """The defect: a label shared by two rule sets. The digest tells them apart."""
    before = resolve_methodology("legacy_v4_16")
    after = replace(before, destination_leg_cap_m=600.0)
    assert after.version == before.version
    assert policy_sha256(after) != policy_sha256(before)
    assert methodology_identity(after)["label"] == methodology_identity(before)["label"]


def test_the_digest_does_not_depend_on_field_order_or_process() -> None:
    policy = resolve_methodology("legacy_v4_16")
    assert policy_sha256(policy) == policy_sha256(replace(policy))


def test_legacy_v4_16_counts_its_aligned_rules() -> None:
    """Aligned is how the policy table records it: a rule that differs from
    ``legacy_v0``. The sub-version is their count, out of every rule there is."""
    legacy = resolve_methodology("legacy_v4_16")
    v0 = resolve_methodology("legacy_v0")
    expected = tuple(
        f.name
        for f in fields(MethodologyPolicy)
        if f.name != "version" and getattr(legacy, f.name) != getattr(v0, f.name)
    )
    assert aligned_rules(legacy) == expected
    identity = methodology_identity(legacy)
    assert identity["sub_version"] == len(expected) == 26
    assert identity["aligned"] == f"26 of {_RULES} aligned"
    assert identity["label"] == f"legacy_v4_16 (26 of {_RULES} aligned)"
    # Aligning one more rule moves the sub-version.
    more = replace(legacy, gtfs_coverage_gate=0.5)
    assert methodology_identity(more)["sub_version"] == 27


@pytest.mark.parametrize("version", ["legacy_v0", "v1"])
def test_only_the_parity_version_has_a_sub_version(version: str) -> None:
    policy = resolve_methodology(version)
    assert aligned_rules(policy) == ()
    assert methodology_identity(policy) == {
        "version": version,
        "label": version,
        "policy_sha256": policy_sha256(policy),
    }


# ---- software ----------------------------------------------------------------


def test_software_versions_keep_library_versions_as_readable_text() -> None:
    """Every entry the code identity hashes, name by name, and the hashed text
    itself unchanged by the readable record."""
    hashed = _code_identity.library_versions()
    versions = _code_identity.software_versions()
    assert ";".join(f"{k}={versions[k]}" for k in _hashed_names(hashed)) == hashed
    assert _code_identity.library_versions() == hashed


def _hashed_names(text: str) -> list[str]:
    return [entry.split("=", 1)[0] for entry in text.split(";")]


def test_software_versions_name_what_the_code_identity_does_not_hash() -> None:
    import pyproj
    from pyproj.database import get_database_metadata

    versions = _code_identity.software_versions()
    assert versions["epsg"] == get_database_metadata("EPSG.VERSION")
    assert versions["proj"] == pyproj.proj_version_str
    assert versions["typst"]
    assert versions["tippecanoe"]
    for key in (
        "duckdb_spatial",
        "duckdb_spatial_proj",
        "duckdb_spatial_gdal",
        "duckdb_spatial_geos",
        "duckdb_spatial_epsg",
    ):
        assert versions[key], key


def test_spatial_versions_it_cannot_read_are_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ghsci.storage.duckdb import spatial_session

    def _no_extension() -> Any:
        raise RuntimeError("spatial extension is not installed")

    monkeypatch.setattr(spatial_session, "_load_spatial_probe", _no_extension)
    spatial_session.spatial_extension_versions.cache_clear()
    try:
        versions = spatial_session.spatial_extension_versions()
    finally:
        spatial_session.spatial_extension_versions.cache_clear()
    assert versions == {
        "duckdb_spatial": "unknown",
        "duckdb_spatial_proj": "unknown",
        "duckdb_spatial_gdal": "unknown",
        "duckdb_spatial_geos": "unknown",
        "duckdb_spatial_epsg": "unknown",
    }


@pytest.mark.parametrize(
    ("banner", "expected"),
    [
        ("tippecanoe v2.79.0\n", "2.79.0"),
        ("v1.36.0", "1.36.0"),
        ("something else", "unknown"),
    ],
)
def test_tippecanoe_version_is_read_from_its_banner(
    banner: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    monkeypatch.setattr(_code_identity.shutil, "which", lambda _: "/bin/tippecanoe")
    monkeypatch.setattr(
        _code_identity.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="", stderr=banner),
    )
    assert _code_identity.tippecanoe_version("tippecanoe") == expected


def test_a_missing_tippecanoe_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_code_identity.shutil, "which", lambda _: None)
    assert _code_identity.tippecanoe_version("no-such-tippecanoe") == "absent"


# ---- OpenLineage datasets ----------------------------------------------------


def _run(**fields: Any) -> Any:
    base = {
        "id": uuid4(),
        "source_id": uuid4(),
        "status": "succeeded",
        "parameters_json": {},
        "details_json": {},
    }
    return SimpleNamespace(**{**base, **fields})


def _asset(uri: str, run: Any, sha: str, **metadata: Any) -> Any:
    return SimpleNamespace(
        storage_uri=uri,
        ingestion_run_id=run.id,
        sha256=sha,
        size_bytes=7,
        format="osm.pbf",
        metadata_json=metadata,
    )


class _Backend:
    """The reads the dataset builder makes, over plain rows."""

    def __init__(self, assets: list[Any], manifests: dict[str, Any]) -> None:
        self.file_asset = SimpleNamespace(list_assets=lambda zone=None: list(assets))
        self.loader_manifest = SimpleNamespace(
            get_manifest=lambda run_id: manifests.get(run_id)
        )


def test_input_datasets_carry_sha256_replication_time_and_doi() -> None:
    osm = _run()
    population = _run(
        details_json={
            "population_source": {"certified": True, "dataset_id": "ghs_pop_2023a"}
        },
        parameters_json={"source_path": "/cache/pop.tif"},
    )
    older = _run()  # a file first registered under an earlier run of its source
    assets = [
        _asset("/cache/osm.pbf", osm, "a" * 64, fetched_from="https://x/osm.pbf"),
        _asset("/cache/pop.tif", older, "b" * 64),
        _asset("/cache/unrelated.tif", older, "c" * 64),
    ]
    manifests = {
        str(osm.id): SimpleNamespace(
            raw_asset_json={"path": "/cache/osm.pbf"},
            standardized_asset_json={
                "metadata_json": {
                    "prepared_osm": {
                        "source_replication_timestamp": "2025-01-02T03:04:05Z"
                    }
                }
            },
        )
    }

    datasets = lineage.input_datasets(
        _Backend(assets, manifests),
        ingestion_runs=[osm, population],
        producer="ghsci/test",
    )

    by_name = {d.name: d for d in datasets}
    assert set(by_name) == {"/cache/osm.pbf", "/cache/pop.tif"}
    pbf = by_name["/cache/osm.pbf"]
    assert pbf.namespace == "file"
    assert pbf.facets["version"]["datasetVersion"] == "a" * 64
    assert pbf.facets["ghsci_input"]["sha256"] == "a" * 64
    assert pbf.facets["ghsci_input"]["replication_timestamp"] == "2025-01-02T03:04:05Z"
    assert pbf.facets["ghsci_input"]["fetched_from"] == "https://x/osm.pbf"
    tif = by_name["/cache/pop.tif"]
    assert (
        tif.facets["ghsci_input"]["doi"]
        == "10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"
    )
    assert tif.facets["ghsci_input"]["ingestion_run_id"] == str(population.id)


def test_output_datasets_name_each_result_set_and_its_methodology() -> None:
    identity = methodology_identity(resolve_methodology("legacy_v4_16"))
    rs = SimpleNamespace(
        id=uuid4(),
        indicator_slug="walkability",
        scenario_id=None,
        network_mode="walk",
        input_fingerprint="f" * 64,
        status="succeeded",
        lineage_json={"methodology": identity},
    )
    project_id = ProjectId(uuid4())
    backend = SimpleNamespace(
        indicator_result=SimpleNamespace(get_result_set=lambda _id: rs)
    )

    (dataset,) = lineage.output_datasets(
        backend, project_id=project_id, result_set_ids=[rs.id], producer="ghsci/t"
    )

    assert dataset.namespace == "ghsci"
    assert dataset.name == f"{project_id}/indicator_result/walk/walkability"
    assert dataset.facets["version"]["datasetVersion"] == str(rs.id)
    facet = dataset.facets["ghsci_result_set"]
    assert facet["result_set_id"] == str(rs.id)
    assert facet["methodology"] == identity
    assert facet["input_fingerprint"] == "f" * 64


def test_a_run_event_carries_software_and_datasets_through_the_serde() -> None:
    (output,) = lineage.output_datasets(
        SimpleNamespace(
            indicator_result=SimpleNamespace(
                get_result_set=lambda _id: SimpleNamespace(
                    id=_id,
                    indicator_slug="x",
                    scenario_id=None,
                    network_mode=None,
                    input_fingerprint="f",
                    status="succeeded",
                    lineage_json={},
                )
            )
        ),
        project_id=ProjectId(uuid4()),
        result_set_ids=[uuid4()],
        producer="ghsci/t",
    )
    event = lineage.make_run_event(
        event_type=lineage.RunState.COMPLETE,
        run_id=RunId(uuid4()),
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        code_version="abc/0.1.0",
        job="indicator_computation",
        software={"numpy": "2.0.0"},
        outputs=[output],
    )
    wire = json.loads(Serde.to_json(event))
    assert wire["run"]["facets"]["ghsci_software"]["versions"] == {"numpy": "2.0.0"}
    assert wire["outputs"][0]["facets"]["ghsci_result_set"]["indicator_slug"] == "x"
    assert wire["inputs"] == []
