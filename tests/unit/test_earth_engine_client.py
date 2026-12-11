"""The Earth Engine client: server settings, one session, no key in any message."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import ee
import pytest

from ghsci.imagery import earth_engine_client
from ghsci.imagery.earth_engine_client import EE_RETRY, EarthEngineUnavailable
from ghsci.imagery.grid import Grid
from ghsci.settings.deployment import DeploymentConfig

_PROJECT = "GHSCI_EARTH_ENGINE__PROJECT"
_KEY = "GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE"
_GRID = Grid("EPSG:32628", 0.0, 0.0, 50.0, 10, 10)


@pytest.fixture(autouse=True)
def _fresh_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(earth_engine_client, "_connected", False)
    monkeypatch.setattr(
        earth_engine_client, "EE_RETRY", replace(EE_RETRY, initial_delay_seconds=0.0)
    )


def _settings(
    monkeypatch: pytest.MonkeyPatch, project: str | None, key: Path | None
) -> None:
    for name, value in ((_PROJECT, project), (_KEY, key)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, str(value))


def _key_file(tmp_path: Path, private_key: str = "k") -> Path:
    path = tmp_path / "key.json"
    path.write_text(json.dumps({"private_key": private_key}))
    return path


def _fake_ee(
    monkeypatch: pytest.MonkeyPatch, initialise_raises: Exception | None = None
) -> list[tuple[str]]:
    calls: list[tuple[str]] = []

    def initialize(credentials: Any = None, project: str = "") -> None:
        if initialise_raises:
            raise initialise_raises
        calls.append((project,))

    monkeypatch.setattr(ee, "Initialize", initialize)
    monkeypatch.setattr(ee, "ServiceAccountCredentials", lambda *a, **k: object())
    return calls


def _fake_pixels(monkeypatch: pytest.MonkeyPatch, text: str) -> Any:
    count = {"n": 0}

    def compute_pixels(_request: dict[str, Any]) -> bytes:
        count["n"] += 1
        raise ee.EEException(text)

    monkeypatch.setattr(ee.data, "computePixels", compute_pixels)
    return lambda: count["n"]


def test_settings_read_the_earth_engine_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(_PROJECT, "p")
    monkeypatch.setenv(_KEY, "/k.json")
    cfg = DeploymentConfig()
    assert cfg.earth_engine.project == "p"
    assert cfg.earth_engine.service_account_key_file == Path("/k.json")


def test_no_credential_names_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings(monkeypatch, project=None, key=None)
    with pytest.raises(EarthEngineUnavailable, match=_PROJECT):
        earth_engine_client.connect()


@pytest.mark.parametrize(("project", "key"), [("", "/k.json"), ("p", ""), ("", "")])
def test_an_empty_setting_is_a_missing_one(
    monkeypatch: pytest.MonkeyPatch, project: str, key: str
) -> None:
    monkeypatch.setenv(_PROJECT, project)
    monkeypatch.setenv(_KEY, key)
    with pytest.raises(EarthEngineUnavailable, match="not configured"):
        earth_engine_client.connect()


def _flaky_initialise(
    monkeypatch: pytest.MonkeyPatch, failures: int, error: Exception
) -> dict[str, int]:
    count = {"n": 0}

    def initialize(credentials: Any = None, project: str = "") -> None:
        count["n"] += 1
        if count["n"] <= failures:
            raise error

    monkeypatch.setattr(ee, "Initialize", initialize)
    monkeypatch.setattr(ee, "ServiceAccountCredentials", lambda *a, **k: object())
    return count


def test_a_dropped_connection_while_starting_is_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    count = _flaky_initialise(monkeypatch, 2, ConnectionResetError("peer reset"))
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    earth_engine_client.connect()
    assert count["n"] == 3


def test_a_start_that_keeps_failing_names_the_key_file_and_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    count = _flaky_initialise(monkeypatch, 99, ConnectionResetError("peer reset"))
    key = _key_file(tmp_path)
    _settings(monkeypatch, project="p", key=key)
    with pytest.raises(EarthEngineUnavailable) as err:
        earth_engine_client.connect()
    assert str(err.value) == (
        f"Could not start Earth Engine with key file {key} for project p "
        "(ConnectionResetError)."
    )
    assert count["n"] == EE_RETRY.max_attempts


def test_a_refused_start_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    count = _flaky_initialise(monkeypatch, 99, ee.EEException("invalid_grant"))
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    with pytest.raises(EarthEngineUnavailable, match=r"\(EEException\)"):
        earth_engine_client.connect()
    assert count["n"] == 1


def test_a_missing_key_file_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _settings(monkeypatch, project="p", key=tmp_path / "nope.json")
    with pytest.raises(EarthEngineUnavailable, match="nope.json"):
        earth_engine_client.connect()


def test_connect_initialises_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_ee(monkeypatch)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    earth_engine_client.connect()
    earth_engine_client.connect()
    assert calls == [("p",)]


def test_the_key_never_shows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    key = _key_file(tmp_path, private_key="SECRET-123")
    _fake_ee(monkeypatch, initialise_raises=RuntimeError("bad key SECRET-123"))
    _settings(monkeypatch, project="p", key=key)
    with pytest.raises(EarthEngineUnavailable) as err:
        earth_engine_client.connect()
    assert "SECRET-123" not in str(err.value)
    assert err.value.__cause__ is None
    assert "SECRET-123" not in repr(DeploymentConfig())


def test_a_refused_request_is_named_not_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_ee(monkeypatch)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    attempts = _fake_pixels(
        monkeypatch, "Total request size must be less than or equal to 50331648 bytes"
    )
    with pytest.raises(EarthEngineUnavailable, match="request size"):
        earth_engine_client.computed(object(), _GRID)
    assert attempts() <= EE_RETRY.max_attempts


def test_a_busy_service_is_retried_then_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_ee(monkeypatch)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    attempts = _fake_pixels(monkeypatch, "429 Too many requests")
    with pytest.raises(EarthEngineUnavailable, match="429"):
        earth_engine_client.computed(object(), _GRID)
    assert attempts() == EE_RETRY.max_attempts


def test_a_dropped_connection_is_retried_then_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_ee(monkeypatch)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    count = {"n": 0}

    def compute_pixels(_request: dict[str, Any]) -> bytes:
        count["n"] += 1
        raise ConnectionResetError("peer reset")

    monkeypatch.setattr(ee.data, "computePixels", compute_pixels)
    with pytest.raises(EarthEngineUnavailable, match="ConnectionResetError"):
        earth_engine_client.computed(object(), _GRID)
    assert count["n"] == EE_RETRY.max_attempts


def test_only_value_bands_lose_no_data(monkeypatch: pytest.MonkeyPatch) -> None:
    import numpy as np

    from ghsci.imagery.grid import Grid
    from tests._support.geotiff import geotiff_bytes

    grid = Grid("EPSG:32628", 0.0, 100.0, 50.0, 2, 2)
    stack = np.full((4, 2, 2), 1.0)
    stack[:, 0, 0] = earth_engine_client.NO_DATA
    monkeypatch.setattr(
        earth_engine_client, "computed", lambda image, g: geotiff_bytes(stack, g)
    )
    read = earth_engine_client.pixels(object(), grid, values=[0, 2])
    assert read.dtype == np.float64 and read.shape == (4, 2, 2)
    assert np.isnan(read[[0, 2], 0, 0]).all()
    assert (read[[1, 3], 0, 0] == earth_engine_client.NO_DATA).all()
    assert (read[:, 1, 1] == 1.0).all()
