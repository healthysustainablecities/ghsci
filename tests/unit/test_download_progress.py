"""Tier 1 — a download's byte count reaches the row of the task waiting on it.

The workflow panel shows how much of a long source download has arrived. The
count is reported from inside both downloaders, through a contextvar the
orchestrator binds on the dispatch thread and on each download step's thread,
and leaves the worker subprocess as an IPC event.
"""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest

from ghsci.loaders._download import (
    bind_download_progress,
    download_to_file,
    report_download_progress,
)
from ghsci.orchestration import worker_ipc
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.orchestration.worker_adapters import WorkerGlobalBackend, stream_emitter
from ghsci.orchestration.worker_ipc import TaskDownloadProgress
from ghsci.orchestration.worker_runner import apply_event
from ghsci.storage.ids import RunId, TaskId

pytestmark = pytest.mark.unit

RUN = RunId(uuid4())
TASK = TaskId(uuid4())


def test_download_to_file_reports_bytes_against_the_declared_size(
    tmp_path: Path,
) -> None:
    body = b"x" * (3 * 1024 * 1024 + 5)
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=body))
    seen: list[tuple[int, int | None]] = []

    with bind_download_progress(lambda done, total: seen.append((done, total))):
        download_to_file(
            "https://example.test/pop.tif",
            tmp_path / "pop.tif",
            timeout_s=5,
            transport=transport,
        )

    assert seen[-1] == (len(body), len(body))
    assert all(total == len(body) for _done, total in seen)
    assert [done for done, _total in seen] == sorted(done for done, _total in seen)


def test_nothing_bound_means_nothing_reported() -> None:
    report_download_progress(1, 2)  # no reporter bound: a no-op, not a raise


def _orchestrator(backend: Any) -> Orchestrator:
    return Orchestrator(
        global_backend=backend,
        project_backend=object(),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=Path("/nonexistent-scratch"),
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
    )


class _Recording:
    """A backend that keeps live progress, with a task namespace that only
    records which step each write was for."""

    def __init__(self) -> None:
        self.calls: list[tuple[TaskId, int, int | None]] = []
        self.task = SimpleNamespace(
            transition_ready=lambda _ids: None,
            mark_task_running=lambda _tid, **_kw: None,
            complete_task=lambda tid, **_kw: SimpleNamespace(node_ref=str(tid)),
        )

    def record_download_progress(
        self, task_id: TaskId, bytes_done: int, bytes_total: int | None
    ) -> None:
        self.calls.append((task_id, bytes_done, bytes_total))


def test_a_download_step_reports_to_its_own_row() -> None:
    """Once a second at most, and always the last chunk."""
    backend = _Recording()
    orch = _orchestrator(backend)

    class _Loader:
        __loader_spec__ = SimpleNamespace(integration_role="osm")

        @classmethod
        def prefetch_source(cls, params: Any, upstreams: Any, **kwargs: Any) -> None:
            for done in (1, 2, 3, 10):
                report_download_progress(done, 10)

    with ThreadPoolExecutor(1) as pool:
        outcome = pool.submit(
            orch._run_download,  # noqa: SLF001
            RUN,
            _Loader,
            TASK,
            {},
            {},
        ).result()

    assert outcome == "succeeded"
    assert backend.calls == [(TASK, 1, 10), (TASK, 10, 10)]


def test_a_failed_progress_write_never_stops_the_download() -> None:
    class _Broken:
        def record_download_progress(self, *_args: Any) -> None:
            raise RuntimeError("database is locked")

    report = _orchestrator(_Broken())._download_reporter(TASK)  # noqa: SLF001

    report(10, 10)  # logged, not raised


def test_the_worker_sends_the_count_and_the_api_keeps_it() -> None:
    stream = io.StringIO()
    worker = WorkerGlobalBackend(
        run_row=object(),  # type: ignore[arg-type]
        emit=stream_emitter(stream),
    )

    worker.record_download_progress(TASK, 120, 385)

    event = worker_ipc.parse_line(stream.getvalue())
    assert event == TaskDownloadProgress(task_id=TASK, bytes_done=120, bytes_total=385)
    api = _Recording()
    apply_event(event, backend=api, bus=None)  # type: ignore[arg-type]
    assert api.calls == [(TASK, 120, 385)]
    # A backend that keeps no live progress is left alone.
    apply_event(event, backend=object(), bus=None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "case", ["cold", "pinned", "warm", "ee", "disabled", "force", "update", "stopped"]
)
def test_water_only_downloads_for_an_unpinned_cold_open_run(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from ghsci._abort import IndicatorAbortedError
    from ghsci.loaders.builtins import _legacy_heat_files as water
    from ghsci.orchestration import orchestrator
    from tests._support.legacy_heat_offline import water_archive

    backend = _Recording()
    orch = _orchestrator(backend)
    catalog = tmp_path / "catalog.sqlite"
    orch._cache_catalog_path = catalog
    orch._params_by_role["urban_heat"] = {
        "method": "legacy_ee" if case == "ee" else "legacy_open",
        "fetch_cache_dir": str(tmp_path),
    }
    orch._cache_enabled = case != "disabled"
    orch._force_refresh = case == "force"
    if case == "update":
        orch._source_update_mode = "check_for_updates"
    if case == "pinned":
        pins = SimpleNamespace(
            list_project_sources=lambda *a: [SimpleNamespace(source_part="water")]
        )
        monkeypatch.setattr(orchestrator, "source_catalog_for", lambda path: pins)

    def transfer(url: str, dest: Path, **kw: Any) -> None:
        report_download_progress(10, 10)
        water_archive(dest)

    monkeypatch.setattr(water, "download_to_file", transfer)
    if case == "warm":
        water.water_polygons_at(
            tmp_path / water.KIND,
            cache_enabled=True,
            cache_catalog_path=catalog,
            force=False,
        )
    stop = threading.Event()
    if case == "stopped":
        stop.set()
    with ThreadPoolExecutor(1) as pool:
        future = orch._start_water(RUN, TASK, pool, stop)
        if case in {"disabled", "force", "update", "ee"}:
            assert future is None
        elif case == "stopped":
            assert future is not None
            with pytest.raises(IndicatorAbortedError):
                future.result()
        else:
            assert future is not None
            future.result()
    assert backend.calls == ([(TASK, 10, 10)] if case == "cold" else [])
