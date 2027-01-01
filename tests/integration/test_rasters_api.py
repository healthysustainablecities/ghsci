"""The raster value-tile route and its TileJSON read files only (ADR 0027, route)."""

from __future__ import annotations

import json
import threading
import time
import zlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import anyio
import numpy as np
import pytest
import rasterio
from cachelib import SimpleCache
from fastapi.testclient import TestClient
from pyproj import Transformer

from ghsci.api import create_app
from ghsci.api.etag import PRIVATE_IMMUTABLE
from ghsci.api.routes import rasters as rasters_route
from ghsci.orchestration.rasters import composite_raster_key
from ghsci.settings import DeploymentConfig
from ghsci.spatial.grid_file import (
    GridWindow,
    layer_digest,
    write_grid_file,
    write_mask_file,
)
from ghsci.spatial.lattice import Lattice
from ghsci.spatial.value_raster import RasterFacts
from ghsci.storage.ids import ProjectId
from tests._support.duckdb_backend import duckdb_backend
from tests._support.value_tiles import cell_pixel, decode_tile
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_data_preparation,
)

pytestmark = pytest.mark.integration

MOLLWEIDE = "ESRI:54009"
KEY = "ab" * 32
GRID, MASK = "9" * 64, "8" * 64
VALUES = np.arange(1.0, 21.0).reshape(4, 5)


def _lattice() -> Lattice:
    x, y = Transformer.from_crs("EPSG:4326", MOLLWEIDE, always_xy=True).transform(
        10.0, 42.0
    )
    return Lattice(MOLLWEIDE, (100.0, 0.0, round(x, -2), 0.0, -100.0, round(y, -2)))


def _write(root: Path, key: str = KEY) -> Path:
    """Publish ``VALUES`` as the grid layer ``key`` of the project whose artifacts are
    under ``root``; the stored file."""
    window = GridWindow(_lattice(), 0, 0, (4, 5))
    state = np.ones((4, 5), dtype=np.uint8)
    digest = layer_digest(GRID, VALUES, state)
    for folder in ("grid", "rasters"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    stored = root / "grid" / f"{digest}.tif"
    write_grid_file(stored, window, VALUES, state)
    write_mask_file(root / "rasters" / f"{MASK}.scope.tif", window, state)
    record = {"value": digest, "rule": "peak", "people": None}
    (root / "rasters" / f"{key}.json").write_text(
        json.dumps(record | {"scope": MASK, "grid": GRID})
    )
    return stored


def _root(tmp_path: Path, pid: UUID) -> Path:
    return tmp_path / "artifacts" / str(pid)


@pytest.fixture
def served(tmp_path: Path) -> Iterator[dict[str, Any]]:
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        app.state.deployment = DeploymentConfig(storage={"data_dir": str(tmp_path)})
        app.state.map_tile_cache = SimpleCache()
        pid = ProjectId(uuid4())
        _write(_root(tmp_path, pid))
        with TestClient(app) as client:
            yield {"app": app, "client": client, "pid": pid, "tmp": tmp_path}


def _base(served: dict[str, Any], key: str = KEY) -> str:
    return f"/api/v1/projects/{served['pid']}/rasters/{key}"


def test_tilejson_lists_tiles_bounds_and_facts(served: dict[str, Any]) -> None:
    response = served["client"].get(f"{_base(served)}.json")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tilejson"] == "3.0.0"
    assert body["tiles"] == [f"{_base(served)}/{{z}}/{{x}}/{{y}}.png"]
    assert body["tileSize"] == 256
    assert body["minzoom"] == 0 and body["maxzoom"] == body["exact_zoom"] + 2
    assert body["vmin"] == 1.0 and body["rule"] == "peak"
    assert body["width"] == 5 and body["height"] == 4
    assert len(body["bounds"]) == 4 and len(body["percentiles"]) == 101
    assert body["crs"].startswith("+proj=moll")
    cache = served["app"].state.map_tile_cache
    assert cache.get(f"raster-facts:{served['pid']}:{KEY}")


def test_tile_png_decodes_to_the_cell_values(served: dict[str, Any]) -> None:
    body = served["client"].get(f"{_base(served)}.json").json()
    facts = RasterFacts.model_validate(body)
    z = facts.exact_zoom
    for row, col in [(0, 0), (2, 3), (3, 4)]:
        (x, y), pixel = cell_pixel(_lattice(), row, col, z)
        response = served["client"].get(f"{_base(served)}/{z}/{x}/{y}.png")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "image/png"
        value = decode_tile(response.content, facts)[pixel]
        assert value == pytest.approx(float(VALUES[row, col]), abs=facts.step)


def test_empty_tile_is_204_and_cached(served: dict[str, Any]) -> None:
    z = 14
    response = served["client"].get(f"{_base(served)}/{z}/0/0.png")
    assert response.status_code == 204
    cache = served["app"].state.map_tile_cache
    assert cache.get(f"raster:{served['pid']}:{KEY}:{z}:0:0") == b""
    # out of the XYZ pyramid: 204 without a render
    assert served["client"].get(f"{_base(served)}/1/2/0.png").status_code == 204


def test_malformed_key_is_422_or_404_without_touching_disk(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def untouchable(*_: Any, **__: Any) -> Any:
        raise AssertionError("a malformed key reached the disk")

    monkeypatch.setattr(rasters_route, "raster_facts", untouchable)
    monkeypatch.setattr(rasters_route, "render_tile", untouchable)
    monkeypatch.setattr(Path, "is_file", untouchable)
    monkeypatch.setattr(Path, "read_bytes", untouchable)
    for key in [
        "ABC",
        "a" * 63,
        "a" * 65,
        "a" * 15 + ".v2.b1",
        KEY + ".v2.b0",
        KEY + ".b1",
        "..x",
    ]:
        assert served["client"].get(f"{_base(served, key)}.json").status_code == 404
        tile = served["client"].get(f"{_base(served, key)}/3/1/1.png")
        assert tile.status_code == 404


def test_unknown_key_is_404_even_outside_the_pyramid(served: dict[str, Any]) -> None:
    unknown = _base(served, "cd" * 32)
    assert served["client"].get(f"{unknown}/1/2/0.png").status_code == 404
    assert served["client"].get(f"{unknown}/1/0/0.png").status_code == 404


def test_tile_misses_read_the_facts_once(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key's file never changes, so its facts are read once per process, not
    from the cache on every tile miss."""
    produced = rasters_route.cached_or_produced
    reads: list[str] = []

    async def counted(request: Any, key: str, produce: Any) -> Any:
        reads.append(key.split(":")[0])
        return await produced(request, key, produce)

    monkeypatch.setattr(rasters_route, "cached_or_produced", counted)
    for x in range(4):
        served["client"].get(f"{_base(served)}/3/{x}/1.png")

    assert reads.count("raster-facts") == 1
    assert reads.count("raster") == 4


def test_composite_key_renders_its_band(served: dict[str, Any]) -> None:
    key = composite_raster_key("cd" * 32, 1)
    root = _root(served["tmp"], served["pid"])
    _write(root).rename(root / "rasters" / f"{key}.tif")
    assert served["client"].get(f"{_base(served, key)}.json").status_code == 200


def test_key_of_another_project_is_404(served: dict[str, Any]) -> None:
    other = f"/api/v1/projects/{uuid4()}/rasters/{KEY}"
    assert served["client"].get(f"{other}.json").status_code == 404
    assert served["client"].get(f"{other}/3/1/1.png").status_code == 404


@pytest.mark.parametrize(
    ("damage", "read_before"),
    [
        ("garbage", False),
        ("cut", False),
        ("other values", False),
        ("gone", False),
        # a tile reads a part of the file: only its facts check the whole
        ("garbage", True),
        ("gone", True),
    ],
)
def test_a_damaged_file_takes_one_layer_off_the_map(
    served: dict[str, Any], damage: str, read_before: bool
) -> None:
    """Its tiles are 404, not blank and not wrong, and the next layer's draw."""
    client, pid = served["client"], served["pid"]
    root = _root(served["tmp"], pid)
    composite = composite_raster_key("cd" * 32, 1)
    stored = _write(root)
    (root / "rasters" / f"{composite}.tif").write_bytes(stored.read_bytes())
    facts = client.get(f"{_base(served, composite)}.json").json()
    z = facts["exact_zoom"]
    (x, y), _ = cell_pixel(_lattice(), 1, 1, z)
    if read_before:
        assert client.get(f"{_base(served)}.json").status_code == 200
    content = stored.read_bytes()
    if damage == "garbage":
        stored.write_bytes(b"damaged")
    elif damage == "cut":
        stored.write_bytes(content[: len(content) // 2])
    elif damage == "gone":
        stored.unlink()
    else:
        with rasterio.open(stored, "r+") as dst:
            dst.write(dst.read(1) + 1, 1)

    tile = client.get(f"{_base(served)}/{z}/{x}/{y}.png")
    assert tile.status_code == 404
    assert tile.headers["cache-control"] == "no-store"
    assert client.get(f"{_base(served)}.json").status_code == 404
    other = client.get(f"{_base(served, composite)}/{z}/{x}/{y}.png")
    assert other.status_code == 200


def test_tile_served_while_project_db_is_locked(served: dict[str, Any]) -> None:
    app, pid = served["app"], served["pid"]
    phase = open_running_data_preparation(app.state.control_plane, pid)
    app.state.worker_supervisor._workers[UUID(phase.id)] = object()  # noqa: SLF001
    client = served["client"]
    assert client.get(f"/api/v1/projects/{pid}/region").status_code == 409
    facts = client.get(f"{_base(served)}.json")
    assert facts.status_code == 200
    (x, y), _ = cell_pixel(_lattice(), 1, 1, facts.json()["exact_zoom"])
    tile = client.get(f"{_base(served)}/{facts.json()['exact_zoom']}/{x}/{y}.png")
    assert tile.status_code == 200


def test_answers_are_private_immutable(served: dict[str, Any]) -> None:
    client = served["client"]
    facts = client.get(f"{_base(served)}.json")
    z = facts.json()["exact_zoom"]
    (x, y), _ = cell_pixel(_lattice(), 0, 0, z)
    answers = [
        facts,
        client.get(f"{_base(served)}/{z}/{x}/{y}.png"),  # rendered
        client.get(f"{_base(served)}/{z}/{x}/{y}.png"),  # cached
        client.get(f"{_base(served)}/{z}/0/0.png"),  # empty
        client.get(f"{_base(served)}/{z}/0/0.png"),  # cached empty
        client.get(f"{_base(served)}/1/5/0.png"),  # outside the pyramid
    ]
    assert [a.status_code for a in answers] == [200, 200, 200, 204, 204, 204]
    assert {a.headers["cache-control"] for a in answers} == {PRIVATE_IMMUTABLE}


def test_renders_never_exceed_the_limiter(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, client = served["app"], served["client"]
    assert client.get(f"{_base(served)}.json").status_code == 200
    # tiles on distinct cache stripes, so only the render limiter holds them back
    locks = app.state.map_tile_locks
    xs: dict[int, int] = {}
    for x in range(1024):
        stripe = zlib.crc32(f"raster:{served['pid']}:{KEY}:10:{x}:0".encode())
        xs.setdefault(stripe % len(locks), x)
    tiles = list(xs.values())[:6]
    assert len(tiles) == 6
    release = threading.Event()
    lock = threading.Lock()
    state = {"now": 0, "max": 0}

    def blocked_render(*_: Any) -> bytes:
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        release.wait(10)
        with lock:
            state["now"] -= 1
        return b"png"

    monkeypatch.setattr(rasters_route, "render_tile", blocked_render)
    limiter = app.state.raster_render_limiter
    with ThreadPoolExecutor(len(tiles)) as pool:
        futures = [
            pool.submit(client.get, f"{_base(served)}/10/{x}/0.png") for x in tiles
        ]
        deadline = time.monotonic() + 10
        # A render counts itself only once its thread runs, after it has its token.
        while (
            state["now"] < 4 or limiter.statistics().tasks_waiting < 2
        ) and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            assert limiter.borrowed_tokens == 4
            assert limiter.statistics().tasks_waiting >= 1
            with lock:
                assert state["now"] == 4
        finally:
            release.set()
        codes = [future.result().status_code for future in futures]
    assert codes == [200] * len(tiles)
    assert state["max"] == 4


def test_tiles_are_drawn_on_threads_that_stay(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thread builds its projections once; one dropped when idle builds them again."""
    names = []

    def draw(*_: Any) -> bytes:
        names.append(threading.current_thread().name)
        return b"png"

    monkeypatch.setattr(rasters_route, "render_tile", draw)
    for x in range(3):
        assert served["client"].get(f"{_base(served)}/3/{x}/1.png").status_code == 200
    assert len(names) == 3
    assert all(name.startswith("raster-render") for name in names)


def test_a_cancelled_request_holds_its_slot_until_the_draw_ends(
    served: dict[str, Any],
) -> None:
    started, release = threading.Event(), threading.Event()

    class Connected:
        app = served["app"]

        async def is_disconnected(self) -> bool:
            return False

    def draw() -> bytes:
        started.set()
        release.wait(10)
        return b"png"

    async def cancel_mid_draw() -> tuple[int, int]:
        limiter = served["app"].state.raster_render_limiter = anyio.CapacityLimiter(4)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(
                rasters_route._render,
                Connected(),
                served["pid"],
                draw,
            )
            await anyio.to_thread.run_sync(started.wait, 10)
            tasks.cancel_scope.cancel()
            with anyio.CancelScope(shield=True):
                await anyio.sleep(0.05)
                held = limiter.borrowed_tokens
                release.set()
        return held, limiter.borrowed_tokens

    assert anyio.run(cancel_mid_draw) == (1, 0)


def _disconnect_after(monkeypatch: pytest.MonkeyPatch, connected_checks: int) -> None:
    answers = iter([False] * connected_checks)

    async def is_disconnected(_: Any) -> bool:
        return next(answers, True)

    monkeypatch.setattr("starlette.requests.Request.is_disconnected", is_disconnected)


def _assert_gone(response: Any) -> None:
    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"


def test_disconnected_client_does_not_render(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: Any) -> Any:
        raise AssertionError("rendered for a client that left")

    monkeypatch.setattr(rasters_route, "raster_facts", never)
    monkeypatch.setattr(rasters_route, "render_tile", never)
    _disconnect_after(monkeypatch, 0)
    _assert_gone(served["client"].get(f"{_base(served)}.json"))
    _assert_gone(served["client"].get(f"{_base(served)}/3/1/1.png"))
    cache = served["app"].state.map_tile_cache
    assert cache.get(f"raster-facts:{served['pid']}:{KEY}") is None
    assert cache.get(f"raster:{served['pid']}:{KEY}:3:1:1") is None


def test_client_that_leaves_while_waiting_for_a_slot_does_not_render(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: Any) -> Any:
        raise AssertionError("rendered for a client that left")

    assert served["client"].get(f"{_base(served)}.json").status_code == 200
    monkeypatch.setattr(rasters_route, "render_tile", never)
    # connected before the wait for a slot, gone once it has one
    _disconnect_after(monkeypatch, 1)
    _assert_gone(served["client"].get(f"{_base(served)}/3/1/1.png"))
    cache = served["app"].state.map_tile_cache
    assert cache.get(f"raster:{served['pid']}:{KEY}:3:1:1") is None
