"""The Earth Engine client: server settings, one session, no key in any message."""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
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


def test_no_credential_names_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings(monkeypatch, project=None, key=None)
    with pytest.raises(EarthEngineUnavailable, match=_PROJECT):
        earth_engine_client.connect()


@pytest.mark.parametrize(("project", "key"), [("", "/k.json"), ("p", "")])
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


def test_a_refused_request_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_ee(monkeypatch)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    _fake_pixels(
        monkeypatch, "Total request size must be less than or equal to 50331648 bytes"
    )
    with pytest.raises(EarthEngineUnavailable, match="request size"):
        earth_engine_client.computed(object(), _GRID)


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


@pytest.fixture
def silent_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[socket.socket]]:
    """Earth Engine as a server that takes each request and never answers; yields
    the connections it took. The library itself is real."""
    from google.auth.credentials import AnonymousCredentials

    taken: list[socket.socket] = []
    with socket.create_server(("127.0.0.1", 0)) as server:

        def accept() -> None:
            while True:
                try:
                    taken.append(server.accept()[0])
                except OSError:
                    return

        threading.Thread(target=accept, daemon=True).start()
        url = f"http://127.0.0.1:{server.getsockname()[1]}"
        monkeypatch.setattr(ee.data, "DEFAULT_CLOUD_API_BASE_URL", url)
        monkeypatch.setattr(
            ee, "ServiceAccountCredentials", lambda *a, **k: AnonymousCredentials()
        )
        ee.Reset()
        yield taken
        ee.Reset()
    for connection in taken:
        connection.close()


def test_a_server_that_never_answers_ends_the_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, silent_server: list[socket.socket]
) -> None:
    """Djibouti's vegetation step waited 50 minutes on a request with no time limit.
    One wait per attempt: the library's own retries would multiply them."""
    monkeypatch.setattr(earth_engine_client, "REQUEST_LIMIT_SECONDS", 0.2)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    raised: list[BaseException] = []

    def start() -> None:
        try:
            earth_engine_client.connect()
        except EarthEngineUnavailable as exc:
            raised.append(exc)

    # In a thread, so that a missing limit fails this test instead of hanging it.
    waiting = threading.Thread(target=start, daemon=True)
    waiting.start()
    waiting.join(timeout=20)

    assert not waiting.is_alive(), "the request is still waiting"
    assert "TimeoutError" in str(raised[0])
    assert len(silent_server) == earth_engine_client.EE_RETRY.max_attempts


@pytest.mark.parametrize(
    ("status", "message", "tried"),
    [
        (503, "The service is currently unavailable.", EE_RETRY.max_attempts),
        (502, "Bad Gateway", EE_RETRY.max_attempts),
        (403, "Rate Limit Exceeded", EE_RETRY.max_attempts),
        (403, "Caller does not have permission", 1),
        (400, "Image.select: no such band", 1),
    ],
)
def test_a_failing_service_is_retried_and_a_refusal_is_not(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status: int,
    message: str,
    tried: int,
) -> None:
    """The library's message leaves out the HTTP status, and its own retries, which
    read it, are off."""
    import httplib2
    from googleapiclient.errors import HttpError

    _fake_ee(monkeypatch)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    count = {"n": 0}

    class Call:
        def execute(self, num_retries: int = 0) -> bytes:
            count["n"] += 1
            body = json.dumps({"error": {"message": message}}).encode()
            raise HttpError(httplib2.Response({"status": status}), body)

    monkeypatch.setattr(
        ee.data, "computePixels", lambda _: ee.data._execute_cloud_call(Call())
    )
    with pytest.raises(EarthEngineUnavailable, match=message):
        earth_engine_client.computed(object(), _GRID)
    assert count["n"] == tried


def test_no_new_attempt_starts_once_the_retry_time_is_spent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_ee(monkeypatch)
    _settings(monkeypatch, project="p", key=_key_file(tmp_path))
    clock = {"now": 0.0}
    monkeypatch.setattr(earth_engine_client, "monotonic", lambda: clock["now"])
    count = {"n": 0}

    def compute_pixels(_request: dict[str, Any]) -> bytes:
        count["n"] += 1
        clock["now"] += earth_engine_client.REQUEST_LIMIT_SECONDS
        raise TimeoutError("read timed out")

    monkeypatch.setattr(ee.data, "computePixels", compute_pixels)
    with pytest.raises(EarthEngineUnavailable, match="read timed out"):
        earth_engine_client.computed(object(), _GRID)
    # 6, 12, 18 and 24 minutes: the fourth ends past the 20 allowed.
    assert count["n"] == 4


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


def test_cells_are_each_squares_mean_in_the_grids_own_lattice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy reads its cells with ``reduceRegions`` (``legacy:2121``); a whole-grid
    ``computePixels`` of the same image can differ (Djibouti, by the grid's width)."""
    from unittest.mock import MagicMock

    import numpy as np

    fake = MagicMock()
    monkeypatch.setattr(earth_engine_client, "ee", fake)
    monkeypatch.setattr(earth_engine_client, "connect", lambda: None)
    answer = {
        "features": [
            {"properties": {"i": 0, "a": 1.0, "a_mask": 1.0}},
            {"properties": {"i": 1, "a_mask": 0.0}},  # no value: null, left out
            {"properties": {"i": 2, "a": 3.0, "a_mask": 0.5}},
            {"properties": {"i": 3, "a": 4.0, "a_mask": 1.0}},
        ]
    }
    monkeypatch.setattr(earth_engine_client, "info", lambda obj: answer)
    grid = Grid("EPSG:32628", 1000.0, 5000.0, 1000.0, 2, 2)

    read = earth_engine_client.cells(fake.Image(), grid, ["a", "a_mask"])

    assert read.dtype == np.float64 and read.shape == (2, 2, 2)
    np.testing.assert_array_equal(read[0], [[1.0, np.nan], [3.0, 4.0]])
    np.testing.assert_array_equal(read[1], [[1.0, 0.0], [0.5, 1.0]])
    squares = [c.args for c in fake.Geometry.Rectangle.call_args_list]
    assert squares[1] == ([2000.0, 4000.0, 3000.0, 5000.0], "EPSG:32628", False)
    kwargs = fake.Image.return_value.reduceRegions.call_args.kwargs
    assert kwargs["crs"] == "EPSG:32628"
    # as legacy asks: a scale on the CRS's own lattice, not a transform (which
    # Earth Engine can answer differently for the same cells)
    assert kwargs["scale"] == 1000.0 and "crsTransform" not in kwargs
    assert kwargs["reducer"] is fake.Reducer.mean.return_value.forEach.return_value
    fake.Reducer.mean.return_value.forEach.assert_called_once_with(["a", "a_mask"])


def test_a_grid_over_earth_engines_listing_limit_is_read_in_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Earth Engine refuses to list more than 5,000 features in one answer
    ("Collection query aborted after accumulating over 5000 elements"): a 100 m grid
    of a small region (Montanaro, about 9,000 squares) is read in parts."""
    from unittest.mock import MagicMock

    import numpy as np

    fake = MagicMock()
    fake.Feature.side_effect = lambda geometry, properties: properties
    fake.FeatureCollection.side_effect = list
    fake.Image.return_value.reduceRegions.side_effect = lambda collection, **_: (
        collection
    )
    monkeypatch.setattr(earth_engine_client, "ee", fake)
    monkeypatch.setattr(earth_engine_client, "connect", lambda: None)
    asked: list[int] = []

    def info(squares: list[dict[str, int]]) -> dict[str, Any]:
        asked.append(len(squares))
        return {
            "features": [
                {"properties": {"i": s["i"], "a": float(s["i"])}} for s in squares
            ]
        }

    monkeypatch.setattr(earth_engine_client, "info", info)
    grid = Grid("EPSG:32628", 0.0, 300.0, 100.0, 3001, 3)

    read = earth_engine_client.cells(fake.Image(), grid, ["a"])

    assert max(asked) <= 5000 and sum(asked) == 9003
    np.testing.assert_array_equal(read.ravel(), np.arange(9003.0))


def test_a_grid_in_degrees_is_read_at_its_scale_in_metres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import MagicMock

    fake = MagicMock()
    monkeypatch.setattr(earth_engine_client, "ee", fake)
    monkeypatch.setattr(earth_engine_client, "connect", lambda: None)
    monkeypatch.setattr(earth_engine_client, "info", lambda obj: {"features": []})
    step = 1000 / 111319.49079327357
    grid = Grid("EPSG:4326", 3 * step, 7 * step, step, 1, 1)
    earth_engine_client.cells(fake.Image(), grid, ["a"])
    kwargs = fake.Image.return_value.reduceRegions.call_args.kwargs
    assert kwargs["scale"] == pytest.approx(1000.0)


def test_a_grid_off_its_crs_lattice_is_refused() -> None:
    with pytest.raises(ValueError, match="lattice"):
        earth_engine_client.cells(
            object(), Grid("EPSG:32628", 500.0, 0.0, 1000.0, 1, 1), ["a"]
        )
