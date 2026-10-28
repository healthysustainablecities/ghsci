"""Each loader's reuse key follows the code it runs, not the deployed commit.

A deploy that touches only the API, the frontend, the indicators or deploy
scripts must leave every loader's key unchanged, so the next run reuses its
output instead of rewriting identical data. So must an edit to another loader:
an edit to the GTFS loader used to move the identity of the network, the grid
and the sample points too. An edit to anything a loader runs, or a library
upgrade, must change it.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from ghsci import _code_identity
from ghsci.loaders import _ingestion

_SRC = Path(_ingestion.__file__).resolve().parents[2]

# Every builtin loader module, by the role it registers.
_MODULES = {
    "region": "region",
    "osm": "osm",
    "gtfs": "gtfs",
    "raster_grid": "raster_grid",
    "network": "network",
    "poi": "poi",
    "open_space": "open_space",
    "sample_points": "sample_point",
}


def _loaders() -> dict[str, type]:
    from ghsci.loaders.registry import loader_registry

    for module in _MODULES.values():
        importlib.import_module(f"ghsci.loaders.builtins.{module}")
    return {
        spec.integration_role: cls
        for cls, spec in loader_registry.all_specs()
        if spec.integration_role in _MODULES
    }


def _files(cls: type) -> set[str]:
    return {p.relative_to(_SRC).as_posix() for p in _ingestion.loader_code_files(cls)}


@pytest.mark.unit
def test_loader_code_identity_covers_prep_code_and_nothing_else() -> None:
    reached = _files(_loaders()["sample_points"])
    assert {
        "ghsci/loaders/builtins/sample_point.py",
        "ghsci/loaders/runner.py",
        "ghsci/roi/_geometry.py",
        # The storage code, chosen at run time: both adapters and the shared
        # modules their reads and writes go through.
        "ghsci/storage/duckdb/columnar_apply.py",
        "ghsci_server/storage_postgres/columnar_apply.py",
        "ghsci/storage/curated_batch.py",
    } <= reached
    assert not any(
        p.startswith(
            (
                "ghsci/api/",
                # The kernels; the loaders do import the cancellation probe
                # (``ghsci/_abort.py``), and that one counts.
                "ghsci/indicators/builtins/",
                "ghsci/orchestration/",
                "ghsci/workflow/",
            )
        )
        for p in reached
    )


@pytest.mark.unit
def test_each_loader_hashes_its_own_module_and_not_another_loaders() -> None:
    loaders = _loaders()
    assert set(loaders) == set(_MODULES)
    for role, cls in loaders.items():
        own = f"ghsci/loaders/builtins/{_MODULES[role]}.py"
        files = _files(cls)
        assert own in files, role
        if role != "gtfs":
            # ``from ghsci.loaders.builtins import _upstreams`` reads one
            # submodule, not every loader the package registers.
            assert not {f for f in files if "gtfs" in f.rsplit("/", 1)[-1]}, role


@pytest.mark.unit
def test_an_edit_to_one_loader_moves_its_identity_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loaders = _loaders()
    _ingestion.loader_code_version.cache_clear()
    before = {
        role: _ingestion.loader_code_version(cls) for role, cls in loaders.items()
    }
    gtfs = (_SRC / "ghsci/loaders/builtins/gtfs.py").resolve()
    read_bytes = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda self: read_bytes(self) + (b"\n_PROBE = 1\n" if self == gtfs else b""),
    )
    _ingestion.loader_code_version.cache_clear()
    try:
        after = {
            role: _ingestion.loader_code_version(cls) for role, cls in loaders.items()
        }
    finally:
        _ingestion.loader_code_version.cache_clear()
    assert {role for role in before if after[role] != before[role]} == {"gtfs"}


@pytest.mark.unit
def test_library_versions_move_loader_code_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    region = _loaders()["region"]
    _ingestion.loader_code_version.cache_clear()
    before = _ingestion.loader_code_version(region)
    _ingestion.loader_code_version.cache_clear()
    monkeypatch.setattr(_code_identity, "library_versions", lambda: "numpy=999")
    try:
        assert _ingestion.loader_code_version(region) != before
    finally:
        _ingestion.loader_code_version.cache_clear()


@pytest.mark.unit
def test_from_a_package_import_a_submodule_reads_the_submodule_only() -> None:
    importer = _SRC / "ghsci/loaders/builtins/raster_grid.py"
    reached = {
        p.relative_to(_SRC).as_posix()
        for p in _code_identity._imported_ghsci_files(importer)  # noqa: SLF001
    }
    assert "ghsci/loaders/builtins/_upstreams.py" in reached
    assert "ghsci/loaders/builtins/__init__.py" not in reached
