"""Regressions from the October loader identity/authoring review."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ghsci.loaders._fingerprint import sha256_files
from ghsci.loaders.builtins import poi
from ghsci.loaders.dag import topological_order
from ghsci.loaders.decorator import LoaderDefinitionError, LoaderSpec, source_loader
from ghsci.loaders.registry import LoaderRegistry, LoaderRegistryError
from tests._support.diagnostics import failure_code

pytestmark = pytest.mark.unit


def test_runner_complexity_stays_bounded() -> None:
    import subprocess
    import sys

    from ghsci.loaders import runner

    check = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--select", "C901", runner.__file__],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr


def test_malformed_supplied_hook_is_rejected() -> None:
    with pytest.raises(LoaderDefinitionError, match="source_fingerprint"):

        @source_loader(
            provider="derived",
            integration_role="review_bad_signature",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        )
        class Bad:
            def derive(self, ctx: Any, upstreams: Any) -> Any: ...
            @staticmethod
            def source_fingerprint() -> str:
                return "not callable by runner"


def _loader(role: str, upstreams: list[str], provider: str = "derived") -> type:
    return type(
        role,
        (),
        {
            "__loader_spec__": LoaderSpec(
                provider=provider,
                integration_role=role,
                transformation_steps=[
                    "derive" if provider == "derived" else "raw_fetch"
                ],
                standardized_contract="vector_v1",
                upstream_loaders=upstreams,
            )
        },
    )


def test_file_set_boundaries_are_unambiguous(tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("a", "b", "c", "d")]
    for path, content in zip(paths, (b"a|b", b"c", b"a", b"b|c"), strict=True):
        path.write_bytes(content)
    assert sha256_files(paths[:2]) != sha256_files(paths[2:])


def test_packaged_taxonomy_bytes_are_source_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = tmp_path / "default.yaml"
    monkeypatch.setattr(poi, "_DEFAULT_WHO_YAML", default)
    default.write_text("first definition")
    before = poi.PoiLoader.source_fingerprint({})
    default.write_text("corrected definition")
    assert poi.PoiLoader.source_fingerprint({}) != before


def test_preset_relative_names_are_semantic(tmp_path: Path) -> None:
    (tmp_path / "presets_version.txt").write_text("v1")
    category = tmp_path / "presets" / "amenity"
    category.mkdir(parents=True)
    preset = category / "school.json"
    preset.write_text('{"tags":{"amenity":"school"}}')
    params = {"id_presets_dir": str(tmp_path)}
    before = poi.PoiLoader.source_fingerprint(params)
    preset.rename(category / "hospital.json")
    assert poi.PoiLoader.source_fingerprint(params) != before


def test_missing_preset_tree_is_not_packaged_defaults(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        poi.PoiLoader.source_fingerprint({"id_presets_dir": str(tmp_path / "missing")})


def test_dag_accepts_one_shot_iterators() -> None:
    root = _loader("root", [])
    child = _loader("child", ["root"])
    registry = LoaderRegistry()
    registry.register(root)
    assert topological_order(iter([child]), registry=registry) == [root, child]


def test_dag_rejects_conflicting_selected_roles() -> None:
    with pytest.raises(LoaderRegistryError, match="multiple|already|conflict"):
        topological_order([_loader("same", []), _loader("same", [], "other")])


def test_dag_allows_the_same_class_twice() -> None:
    root = _loader("root", [])
    assert topological_order([root, root]) == [root]


def test_missing_required_method_fails_before_registration() -> None:
    with pytest.raises(LoaderDefinitionError, match="derive"):

        @source_loader(
            provider="derived",
            integration_role="review_missing_derive",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        )
        class Missing:
            def dervie(self, ctx: Any, upstreams: Any) -> Any: ...


def test_file_set_relocation_preserves_identity(tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    first.write_bytes(b"same input")
    second.write_bytes(first.read_bytes())
    assert sha256_files([first]) == sha256_files([second])


def test_source_digest_is_bounded_and_content_addressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ghsci import _code_identity as identity

    calls = []
    original = identity.canonical_source

    def counted(source: str | bytes) -> str:
        calls.append(source)
        return original(source)

    monkeypatch.setattr(identity, "canonical_source", counted)
    identity.source_digest.cache_clear()
    try:
        before = identity.source_digest(b"value = 1")
        assert identity.source_digest(b"value = 1") == before
        assert len(calls) == 1
        assert identity.source_digest(b"value = 2") != before
        assert identity.source_digest(b"not valid python !").startswith("bytes:")
        for i in range(1100):
            identity.source_digest(f"value = {i}".encode())
        assert identity.source_digest.cache_info().currsize == 1024
    finally:
        identity.source_digest.cache_clear()


def test_gtfs_library_version_is_computational_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ghsci import _code_identity as identity

    original = identity.importlib.metadata.version
    identity.library_versions.cache_clear()
    before = identity.library_versions()
    monkeypatch.setattr(
        identity.importlib.metadata,
        "version",
        lambda name: "future" if name == "gtfs-kit" else original(name),
    )
    identity.library_versions.cache_clear()
    try:
        assert identity.library_versions() != before
    finally:
        identity.library_versions.cache_clear()


@pytest.mark.parametrize("index", [[0, 1, 2, 3], [7, 9, 11, 13], [1, 1, 2, 2]])
def test_prepared_gtfs_times_preserve_exact_gate(index: list[int]) -> None:
    import pandas as pd

    from ghsci.loaders.builtins._gtfs_calendar import (
        _effective_seconds,
        in_window_stop_times,
    )

    table = pd.DataFrame(
        {
            "trip_id": ["a", "b", "a", "a"],
            "departure_time": [
                "07:00:00",
                "19:00:00",
                None,
                "99999999999999999999:00:00",
            ],
            "arrival_time": [None, None, "25:00:00", None],
        },
        index=index,
    )
    args = {"start_hhmmss": "07:00:00", "end_hhmmss": "25:00:00"}
    for active in ({"a"}, {"b"}, {"a", "b"}, set()):
        expected = in_window_stop_times(table, active, **args)
        actual = in_window_stop_times(
            table, active, effective_seconds=_effective_seconds(table), **args
        )
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)


def test_gtfs_date_loop_parses_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import pandas as pd

    from ghsci.loaders.builtins import _gtfs_calendar as calendar
    from ghsci.loaders.builtins import gtfs

    calls = []
    original = calendar._effective_seconds

    def counted(table: Any) -> Any:
        calls.append(table)
        return original(table)

    monkeypatch.setattr(calendar, "_effective_seconds", counted)
    feed = SimpleNamespace(
        trips=pd.DataFrame({"trip_id": ["a"], "service_id": ["s"]}),
        stop_times=pd.DataFrame(
            {"trip_id": ["a"], "stop_id": ["stop"], "departure_time": ["07:00:00"]}
        ),
        get_active_services=lambda date: ["s"],
    )
    assert gtfs._in_window_counts_and_days(
        feed=feed,
        dates=["20250401", "20250402"],
        time_start="07:00:00",
        time_end="19:00:00",
    ) == ({"stop": 1}, {"stop": 2})
    assert len(calls) == 1


@pytest.mark.parametrize("damage", ["missing", "size", "checksum", "symlink"])
def test_required_artifact_detects_damage(tmp_path: Path, damage: str) -> None:
    from ghsci.loaders._artifact_cache import (
        CacheBuildResult,
        required_artifact,
        required_artifacts_available,
    )

    member = tmp_path / "nodes.parquet"
    member.write_bytes(b"complete")
    proof = required_artifact(
        CacheBuildResult(root_path=tmp_path, outcome="built"), [member.name]
    )
    assert required_artifacts_available([proof], None)
    if damage == "missing":
        member.unlink()
    elif damage == "size":
        member.write_bytes(b"short")
    elif damage == "checksum":
        member.write_bytes(b"corrupt!")
    else:
        other = tmp_path / "other"
        member.rename(other)
        member.symlink_to(other)
    assert not required_artifacts_available([proof], None)


@pytest.mark.parametrize("abort", [False, True])
def test_ghsl_extraction_is_bounded_and_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, abort: bool
) -> None:
    import zipfile

    from ghsci._abort import IndicatorAbortedError, bind_abort_check
    from ghsci.loaders.builtins._population_fetch import _download_extract_ghsl_tile

    payload = b"raster" * 400_000
    with zipfile.ZipFile(tmp_path / "ghsl_E2025_R1_C1.zip", "w") as archive:
        archive.writestr("tile.tif", payload)
    reads = []
    original = zipfile.ZipExtFile.read

    def bounded(member: Any, n: int = -1) -> bytes:
        assert 0 < n <= 1024 * 1024
        reads.append(n)
        return original(member, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", bounded)
    with bind_abort_check(lambda: abort):
        if abort:
            with pytest.raises(IndicatorAbortedError):
                _download_extract_ghsl_tile(2025, 1, 1, tmp_path, 10)
            assert not (tmp_path / "ghsl_E2025_R1_C1.tif").exists()
        else:
            path = _download_extract_ghsl_tile(2025, 1, 1, tmp_path, 10)
            assert path.read_bytes() == payload
    assert reads
    assert not list(tmp_path.glob("*.part-*"))


def test_ghsl_web_page_instead_of_a_zip_reads_as_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JRC redirects every tile to a 200 HTML page while its server is down."""
    from ghsci.loaders.builtins import _population_fetch as pf

    def _page(_url: str, dest: Path, **_kwargs: Any) -> None:
        dest.write_text("<!DOCTYPE html><title>Temporary unavailability</title>")

    monkeypatch.setattr(pf, "download_to_file", _page)
    with pytest.raises(
        ValueError, match="population data service is unavailable"
    ) as caught:
        pf._download_extract_ghsl_tile(2025, 4, 19, tmp_path, 10)
    assert failure_code(caught.value) == "source_fetch_failed"
