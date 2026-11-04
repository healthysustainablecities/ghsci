"""Temporary sessions have bounded, exception-safe, serialized lifetimes."""

from pathlib import Path
from typing import Any

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import spatial_session as module
from ghsci.storage.duckdb.transactions import serialization_lock


def test_session_has_limits_and_cleans_scratch(tmp_path: Path) -> None:
    settings = DeploymentConfig.model_validate(
        {
            "executor": {
                "cpu_workers": 2,
                "worker_memory_limit_bytes": 512 * 1024**2,
                "worker_scratch_limit_bytes": 64 * 1024**2,
            },
        }
    )
    with module.spatial_session(deployment=settings, scratch_dir=tmp_path) as con:
        assert con.execute("SELECT current_setting('threads')").fetchone()[0] == 2
        assert (
            con.execute("SELECT current_setting('memory_limit')").fetchone()[0]
            == "128.0 MiB"
        )
        assert (
            con.execute("SELECT current_setting('max_temp_directory_size')").fetchone()[
                0
            ]
            == "64.0 MiB"
        )
        spill = Path(
            con.execute("SELECT current_setting('temp_directory')").fetchone()[0]
        )
        assert spill.is_dir() and spill.parent == tmp_path
        assert (
            con.execute("SELECT ST_AsText(ST_Point(1, 2))").fetchone()[0]
            == "POINT (1 2)"
        )
    assert not spill.exists()


def test_bootstrap_is_locked_and_closes_on_failure(
    monkeypatch: Any, tmp_path: Path
) -> None:
    events = []

    class Raw:
        def cursor(self) -> Any:
            return self

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            assert serialization_lock()._is_owned()
            events.append(sql)
            raise RuntimeError("extension unavailable")

        def close(self) -> None:
            assert serialization_lock()._is_owned()
            events.append("close")

    def connect(*args: Any, **kwargs: Any) -> Any:
        assert serialization_lock()._is_owned()
        return Raw()

    monkeypatch.setattr(module.duckdb, "connect", connect)
    with pytest.raises(RuntimeError, match="extension unavailable"):
        with module.spatial_session(scratch_dir=tmp_path):
            pytest.fail("must not yield")
    assert events[0] == "LOAD spatial;" and "close" in events
    assert not list(tmp_path.iterdir())


def test_query_failure_cleans_scratch(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cancelled"):
        with module.spatial_session(scratch_dir=tmp_path):
            raise ValueError("cancelled")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", [None, "not found", "ABI mismatch"])
def test_cached_extensions_are_loaded_without_install(failure: str | None) -> None:
    from ghsci.storage.duckdb.connection import _load_spatial

    calls: list[str] = []

    class Connection:
        def execute(self, sql: str) -> None:
            calls.append(sql)
            if len(calls) == 1 and failure:
                raise module.duckdb.IOException(failure)

    if failure == "ABI mismatch":
        with pytest.raises(module.duckdb.IOException, match="ABI mismatch"):
            _load_spatial(Connection())
        assert calls == ["LOAD spatial;"]
    else:
        _load_spatial(Connection())
        assert calls == (
            ["LOAD spatial;", "SET GLOBAL geometry_always_xy = true;"]
            if failure is None
            else [
                "LOAD spatial;",
                "INSTALL spatial;",
                "LOAD spatial;",
                "SET GLOBAL geometry_always_xy = true;",
            ]
        )
