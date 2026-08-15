"""Certification-runner gates are deterministic and fail closed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.certify_columnar_network_matrix import (
    _artifact_hashes,
    _certify_fixture,
    _implementation_sha256,
    _percentile,
    _run_worker,
)


@pytest.mark.unit
def test_percentile_uses_bounded_linear_interpolation() -> None:
    assert _percentile([1.0], 0.95) == 1.0
    assert _percentile([1.0, 2.0, 3.0, 4.0, 5.0], 0.95) == pytest.approx(4.8)


def _result(backend: str, run: int) -> dict[str, Any]:
    columnar = backend == "columnar_v1"
    return {
        "backend": backend,
        "wall_seconds": (2.0 + run / 10) if columnar else (10.0 + run / 10),
        "peak_rss_bytes": 100,
        "spill_bytes": 20 if columnar else 0,
        "nodes": 10,
        "edges": 20,
        "semantic_network_sha256": "a" * 64,
        "artifact_sha256": {
            "nodes.parquet": "b" * 64,
            "edges.parquet": "c" * 64,
        },
    }


@pytest.mark.unit
def test_fixture_gate_requires_parity_speed_memory_and_determinism(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "scripts.certify_columnar_network_matrix._run_worker",
        lambda *, fixture, backend, run_number, results_dir, reuse_result: _result(
            backend, run_number
        ),
    )
    pbf = tmp_path / "city.osm.pbf"
    pbf.write_bytes(b"fixture")
    fixture = {
        "id": "city",
        "classifications": ["small"],
        "pbf": str(pbf),
        "pbf_sha256": "d" * 64,
        "region_sha256": "e" * 64,
        "target_crs": "EPSG:32632",
        "minimum_p95_speedup": 2.0,
        "max_peak_rss_bytes": 200,
        "max_spill_bytes": 40,
    }

    certified = _certify_fixture(
        fixture,
        legacy_runs=3,
        columnar_runs=5,
        root=tmp_path / "results",
        reuse_results=False,
    )
    assert certified["gate_pass"] is True
    assert certified["issues"] == []
    assert certified["p95_speedup"] > 4


@pytest.mark.unit
def test_fixture_gate_reports_every_independent_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _failed_result(
        *,
        fixture: dict[str, Any],
        backend: str,
        run_number: int,
        results_dir: Path,
        reuse_result: bool,
    ) -> dict[str, Any]:
        result = _result(backend, run_number)
        if backend == "columnar_v1":
            result["wall_seconds"] = 20.0
            result["peak_rss_bytes"] = 300
            result["spill_bytes"] = 50
            result["semantic_network_sha256"] = "e" * 64
            result["artifact_sha256"] = {
                "nodes.parquet": str(run_number) * 64,
                "edges.parquet": "c" * 64,
            }
        return result

    monkeypatch.setattr(
        "scripts.certify_columnar_network_matrix._run_worker", _failed_result
    )
    pbf = tmp_path / "city.osm.pbf"
    pbf.write_bytes(b"fixture")
    certified = _certify_fixture(
        {
            "id": "city",
            "classifications": ["small"],
            "pbf": str(pbf),
            "pbf_sha256": "d" * 64,
            "region_sha256": "e" * 64,
            "target_crs": "EPSG:32632",
            "minimum_p95_speedup": 2.0,
            "max_peak_rss_bytes": 200,
            "max_spill_bytes": 40,
        },
        legacy_runs=3,
        columnar_runs=5,
        root=tmp_path / "results",
        reuse_results=False,
    )
    assert certified["gate_pass"] is False
    assert set(certified["issues"]) == {
        "scientific_content_mismatch",
        "columnar_artifact_nondeterministic",
        "p95_speedup_below_gate",
        "peak_rss_above_gate",
        "spill_above_gate",
    }


@pytest.mark.unit
def test_reuse_requires_intact_artifacts(tmp_path: Path) -> None:
    root = tmp_path / "results"
    run_root = root / "city" / "columnar_v1" / "run-01"
    run_root.mkdir(parents=True)
    (run_root / "nodes.parquet").write_bytes(b"nodes")
    (run_root / "edges.parquet").write_bytes(b"edges")
    result = {
        **_result("columnar_v1", 1),
        "implementation_sha256": _implementation_sha256(),
        "artifact_sha256": _artifact_hashes(run_root),
    }
    result_path = run_root.parent / "run-01.json"
    result_path.write_text(json.dumps(result))
    fixture = {"id": "city"}

    reused = _run_worker(
        fixture=fixture,
        backend="columnar_v1",
        run_number=1,
        results_dir=root,
        reuse_result=True,
    )
    assert reused["semantic_network_sha256"] == "a" * 64

    (run_root / "edges.parquet").write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        _run_worker(
            fixture=fixture,
            backend="columnar_v1",
            run_number=1,
            results_dir=root,
            reuse_result=True,
        )


@pytest.mark.unit
def test_reuse_rejects_stale_implementation_fingerprint(tmp_path: Path) -> None:
    root = tmp_path / "results"
    run_root = root / "city" / "columnar_v1" / "run-01"
    run_root.mkdir(parents=True)
    (run_root / "nodes.parquet").write_bytes(b"nodes")
    (run_root / "edges.parquet").write_bytes(b"edges")
    result = {
        **_result("columnar_v1", 1),
        "implementation_sha256": "0" * 64,
        "artifact_sha256": _artifact_hashes(run_root),
    }
    (run_root.parent / "run-01.json").write_text(json.dumps(result))

    with pytest.raises(RuntimeError, match="stale implementation fingerprint"):
        _run_worker(
            fixture={"id": "city"},
            backend="columnar_v1",
            run_number=1,
            results_dir=root,
            reuse_result=True,
        )
