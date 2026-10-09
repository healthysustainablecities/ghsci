"""Tier 2 — the in-kernel cancellation seam (`ghsci.indicators._abort`).

Cancellation is polled between tasks, and in-flight kernels drain — they hold
the serialization lock and run native work, so they cannot be yanked. The
abort probe is what lets a minutes-long kernel notice a cancelled run at a
block boundary. Two contracts matter: the probe is inert unless bound (kernel
unit calls stay pure), and a kernel that exits via `IndicatorAbortedError`
lands its task in `cancelled` — not `failed`, no failure envelope, exactly
like the tasks the same cancellation stopped from starting.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators._abort import (
    IndicatorAbortedError,
    bind_abort_check,
    raise_if_aborted,
)
from ghsci.orchestration.dag import ApplyDagPlan
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.storage.ids import RunId, TaskId
from ghsci.storage.interfaces.task import TaskRow, TaskWrite

pytestmark = pytest.mark.unit

RUN = RunId(uuid4())


def test_the_probe_is_inert_unless_bound() -> None:
    raise_if_aborted()  # no binding: no-op

    with bind_abort_check(lambda: False):
        raise_if_aborted()  # bound but not cancelled: no-op
        with pytest.raises(IndicatorAbortedError):
            with bind_abort_check(lambda: True):
                raise_if_aborted()
        raise_if_aborted()  # inner binding restored on exit

    raise_if_aborted()  # outer binding restored on exit


def test_an_error_raised_after_cancel_is_the_cancellation() -> None:
    """A cancel interrupts the running statement, which raises the engine's own
    error. Once the run is cancelled that error is the cancellation; before,
    it is a failure like any other."""
    interrupted = RuntimeError("canceling statement due to user request")
    with pytest.raises(IndicatorAbortedError) as caught:
        with bind_abort_check(lambda: True):
            raise interrupted
    assert caught.value.__cause__ is interrupted

    with pytest.raises(RuntimeError):
        with bind_abort_check(lambda: False):
            raise interrupted


# ---- task classification through the orchestrator's settle path ----------
# Harness shape follows test_indicator_ready_set_scheduling.py.


def _task(node_ref: str) -> TaskWrite:
    return TaskWrite(
        id=TaskId(uuid4()),
        run_id=RUN,
        kind="indicator_compute",
        node_ref=node_ref,
        depends_on_task_ids=[],
    )


class _FakeTaskRepo:
    def __init__(self, tasks: list[TaskWrite]) -> None:
        self._by_id = {t.id: t for t in tasks}
        self.statuses: dict[str, str] = {}
        self.failures: dict[str, Any] = {}

    def _row(self, tid: TaskId, status: str) -> TaskRow:
        write = self._by_id[tid]
        return TaskRow(
            id=write.id,
            run_id=write.run_id,
            kind=write.kind,
            node_ref=write.node_ref,
            depends_on_task_ids=list(write.depends_on_task_ids),
            status=status,  # type: ignore[arg-type]
            created_at=datetime.now(UTC),
        )

    def transition_ready(self, task_ids: list[TaskId]) -> None:
        for tid in task_ids:
            self.statuses[self._by_id[tid].node_ref] = "ready"

    def get(self, tid: TaskId) -> TaskRow:
        return self._row(tid, "ready")

    def mark_task_running(self, tid: TaskId, *, started_at: Any) -> TaskRow:
        self.statuses[self._by_id[tid].node_ref] = "running"
        return self._row(tid, "running")

    def complete_task(self, tid: TaskId, *, status: str, **kwargs: Any) -> TaskRow:
        self.statuses[self._by_id[tid].node_ref] = status
        return self._row(tid, status)


class _FakeGlobal:
    def __init__(self, task: _FakeTaskRepo) -> None:
        self.task = task

    def complete_task_with_incident(
        self, tid: TaskId, *, failure: Any, status: str, **kwargs: Any
    ) -> TaskRow:
        self.task.failures[self.task._by_id[tid].node_ref] = failure
        return self.task.complete_task(tid, status=status, **kwargs)


class _AbortingWorker:
    """A kernel that noticed the cancellation flag mid-computation."""

    def run_indicator(self, slug: str, **kwargs: Any) -> Any:
        raise IndicatorAbortedError


def test_an_aborted_kernel_lands_cancelled_not_failed() -> None:
    tasks = [_task("slow_density")]
    plan = ApplyDagPlan(
        tasks=tasks,
        loader_classes=[],
        indicator_slugs=["slow_density"],
        indicator_task_ids=[t.id for t in tasks],
        loader_task_ids=[],
    )
    repo = _FakeTaskRepo(tasks)
    orch = Orchestrator(
        global_backend=_FakeGlobal(repo),  # type: ignore[arg-type]
        project_backend=object(),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=Path("/nonexistent-scratch"),
        code_version="test",
        loader_classes=[],
        indicator_slugs=["slow_density"],
        sources={},
    )

    succeeded, any_failed, cancelled = orch._dispatch_indicators(
        RUN, plan, _AbortingWorker()
    )

    assert repo.statuses["slow_density"] == "cancelled"
    assert (len(succeeded), any_failed) == (0, False)
    assert repo.failures == {}, "an abort must not file a failure envelope"
    # The run-level flag must come from the settle path itself: when the
    # aborted kernel is the LAST outstanding task (this plan), the dispatch
    # loop exits before its next-pass cancellation poll — relying on the poll
    # aggregates the run "succeeded" around a cancelled task. (Found by
    # adversarial review; this assertion is the regression pin.)
    assert cancelled is True


def test_bounded_dijkstra_honours_a_bound_abort() -> None:
    """The grid access kernels run ONE rustworkx search; the cutoff visitor
    now consults the probe (window-start, so even a tiny graph aborts on its
    first discovery). Without this, a metro-scale search pinned a cancelled
    run until it finished on its own."""
    import rustworkx as rx

    from ghsci.indicators.builtins._accessibility_core import (
        _bounded_dijkstra_distances,
    )

    graph = rx.PyGraph()
    a, b, c = graph.add_nodes_from([None, None, None])
    graph.add_edge(a, b, 1.0)
    graph.add_edge(b, c, 1.0)

    # Unbound / not cancelled: the search completes and honours the cutoff.
    distances = _bounded_dijkstra_distances(graph, [a], cutoff=1.5)
    assert set(distances) == {a, b}

    with bind_abort_check(lambda: True):
        with pytest.raises(IndicatorAbortedError):
            _bounded_dijkstra_distances(graph, [a], cutoff=1.5)


def test_grid_access_origin_loop_honours_a_bound_abort() -> None:
    """The post-search scoring loop checks the probe too, so the tail of a
    metro-scale origin sweep stays responsive."""
    from ghsci.indicators.builtins import grid_accessibility as ga

    class _Loc:
        connector_distance = 0.0
        n1 = 0
        n2 = 0
        n1_distance = 0.0
        n2_distance = 0.0

    routing = ga._GridRoutingContext(
        rx_graph=None,
        edge_index=None,
        origins=(("f1", _Loc()),),
        network_crs="EPSG:3857",
    )
    params = ga.GridAccessibilityParams()
    spec = ga.GRID_ACCESSIBILITY[0]

    with bind_abort_check(lambda: True):
        with pytest.raises(IndicatorAbortedError):
            list(ga._score_rows(routing, {}, params, spec))


def test_the_canonical_grid_scan_honours_a_bound_abort(tmp_path: Path) -> None:
    """The LOADER side of the same seam.

    Cancellation was polled only between loaders, so a cancel landing inside
    one waited for it to finish. A metro-scale population grid materialises
    hundreds of thousands of cells in a single task, which made Cancel do
    nothing for the whole of it while still reporting success. The scan and
    the emit loop now consult the probe at block granularity.

    Bound-and-cancelled is the assertion; the unbound case is covered by
    `test_the_probe_is_inert_unless_bound` and by every other canonical-grid
    test, none of which binds anything and all of which still run.
    """
    from tests.unit.test_raster_grid_canonical import _aoi_4326, _run

    with bind_abort_check(lambda: True):
        with pytest.raises(IndicatorAbortedError):
            _run(tmp_path, _aoi_4326())


# ---- waits that are not kernels: downloads, cache leases, prefetch --------
# Measured: a Cancel waited 12 minutes for a 93 MB country file still trickling
# in, on a prefetch thread the probe never reached. Each wait below now leaves
# at its next chunk or poll.


class _Bus:
    def is_cancelled(self, run_id: Any = None) -> bool:
        return True


def test_a_download_stops_between_chunks_when_cancelled(tmp_path: Path) -> None:
    import httpx

    from ghsci.loaders._download import download_to_file

    sent: list[int] = []

    def body() -> Any:
        for i in range(5):
            sent.append(i)
            yield b"x" * (1024 * 1024)

    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body()))
    dest = tmp_path / "country.tif"
    with bind_abort_check(lambda: len(sent) > 1), pytest.raises(IndicatorAbortedError):
        download_to_file(
            "https://example.org/x.tif", dest, timeout_s=5.0, transport=transport
        )

    assert len(sent) < 5
    assert not dest.exists()
    assert not list(tmp_path.glob("*.part*"))


def test_the_osm_download_stops_between_chunks_when_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from ghsci.loaders.builtins.osm import _land_osm_extract
    from ghsci.loaders.types import ResolvedSource

    sent: list[int] = []

    class Stream:
        status_code = 200
        headers: dict[str, str] = {}

        def __enter__(self) -> Stream:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def raise_for_status(self) -> None:
            return None

        def iter_bytes(self, _size: int) -> Any:
            for i in range(5):
                sent.append(i)
                yield b"x"

    monkeypatch.setattr("httpx.stream", lambda method, url, **kwargs: Stream())
    resolved = ResolvedSource(
        source_key="osm:test",
        provider="osm_extract",
        source_uri="https://download.example.org/nord-ovest-latest.osm.pbf",
        identity_sha256="ident",
        validator_kind="md5",
        validator_value=hashlib.md5(b"xxxxx").hexdigest(),  # noqa: S324
        resolved_at=datetime.now(UTC),
        metadata={"extract_id": "geofabrik:nord-ovest"},
    )
    with bind_abort_check(lambda: len(sent) > 1), pytest.raises(IndicatorAbortedError):
        _land_osm_extract(
            resolved,
            fetch_timeout_seconds=5.0,
            base_dir=tmp_path / "osm",
            cache_enabled=True,
            cache_catalog_path=None,
            force=False,
        )

    assert len(sent) < 5
    assert not list((tmp_path / "osm").rglob("*.osm.pbf"))


def test_a_cancelled_run_stops_waiting_for_another_builder(tmp_path: Path) -> None:
    """The lease wait lasts as long as someone else's build — up to two hours.
    The cancelled waiter leaves; the builder carries on and publishes."""
    import threading
    import time

    from ghsci.cache import ArtifactCache

    cache = ArtifactCache(tmp_path / "global.sqlite")
    entered = threading.Event()
    release = threading.Event()

    def build(staging: Path) -> None:
        entered.set()
        release.wait(5)
        (staging / "data.bin").write_bytes(b"one")

    def get() -> Any:
        return cache.get_or_build(
            tmp_path / "objects" / "artifact",
            ["data.bin"],
            build,
            artifact_key="d" * 64,
            artifact_kind="test",
            producer="test",
            producer_version="1",
        )

    builder = threading.Thread(target=get)
    builder.start()
    assert entered.wait(5)
    started = time.monotonic()
    with bind_abort_check(lambda: True), pytest.raises(IndicatorAbortedError):
        get()
    waited = time.monotonic() - started
    release.set()
    builder.join(10)

    assert waited < 2
    assert get().outcome == "hit"


def test_download_threads_see_the_run_cancel() -> None:
    """The probe is a contextvar, so a pool thread starts without it; dispatch
    then shut the pool down with ``wait=True`` and waited out every download.
    A download that notices lands its own step ``cancelled``."""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    download = _task("OpenStreetMap.osm.download")
    repo = _FakeTaskRepo([download])
    orch = Orchestrator(
        global_backend=_FakeGlobal(repo),  # type: ignore[arg-type]
        project_backend=object(),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=Path("/nonexistent-scratch"),
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
        event_bus=_Bus(),  # type: ignore[arg-type]
    )
    seen: list[str] = []

    class _Loader:
        __loader_spec__ = SimpleNamespace(integration_role="osm")

        @classmethod
        def prefetch_source(cls, params: Any, upstreams: Any, **kwargs: Any) -> None:
            try:
                raise_if_aborted()
            except IndicatorAbortedError:
                seen.append("aborted")
                raise

    with ThreadPoolExecutor(1) as pool:
        outcome = pool.submit(
            orch._run_download,  # noqa: SLF001
            RUN,
            _Loader,
            download.id,
            {},
            {},
        ).result()

    assert seen == ["aborted"]
    assert outcome == "cancelled"
    assert repo.statuses["OpenStreetMap.osm.download"] == "cancelled"
