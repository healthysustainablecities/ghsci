"""Tier 2 — the storage sweep's control flow.

Every path here is one an operator only ever meets in production: a deploy
starting mid-sweep, an administrator deleting an account while it runs, a
shutdown, a misconfigured pair of storage roots. None of them is observable by
hand, and all of them decide whether the cache is left correct or quietly
wrong — so they are pinned with a fake coordinator that counts lease
acquisitions rather than by watching a real sweep and hoping.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ghsci.api import usage_sweep
from ghsci.api.errors import MaintenanceInProgressError
from ghsci.api.usage_sweep import SweepState, run_sweep
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.interfaces.user_usage import UserStorageUsage

NOW = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)


class FakeCoordinator:
    """Counts shared-lease enter/exit, and can refuse on demand.

    `refuse_on` is the set of 0-based acquisition ordinals that raise, which is
    how "the third account collided with a deletion" gets expressed exactly.
    """

    def __init__(
        self, *, refuse_on: set[int] | None = None, blocked: bool = False
    ) -> None:
        self.entered = 0
        self.exited = 0
        self.refuse_on = refuse_on or set()
        self.admission_blocked = blocked

    @asynccontextmanager
    async def shared(self) -> Any:
        ordinal = self.entered
        self.entered += 1
        if ordinal in self.refuse_on:
            raise MaintenanceInProgressError()
        try:
            yield None
        finally:
            self.exited += 1


class FakePlane:
    def __init__(self, records: list[_Record]) -> None:
        self.written: list[UserStorageUsage] | None = None
        self.user_usage = self
        self.project_config = self
        self._records = records

    def list_projects(self) -> list[_Record]:
        return self._records

    def replace_all(self, rows: list[UserStorageUsage]) -> None:
        self.written = list(rows)


class _Record:
    def __init__(self, project_id: str, owner_id: str | None) -> None:
        self.id = project_id
        self.owner_id = owner_id


class _User:
    def __init__(self, user_id: str) -> None:
        self.id = user_id


class FakeRuntime:
    def __init__(self, user_ids: list[str]) -> None:
        self._users = [_User(u) for u in user_ids]
        self.store = self

    @asynccontextmanager
    async def _unused(self) -> Any:  # pragma: no cover - shape only
        yield None

    def repository(self) -> Any:
        users = self._users

        class _Repo:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def list_users(self) -> list[_User]:
                return users

        return _Repo()


class FakeApp:
    def __init__(self, state: Any) -> None:
        self.state = state


def _app(
    tmp_path: Path,
    *,
    user_ids: list[str],
    records: list[_Record] | None = None,
    coordinator: Any = None,
    overlap: bool = False,
) -> tuple[FakeApp, FakePlane]:
    data_dir = tmp_path / "data"
    (data_dir / "artifacts").mkdir(parents=True, exist_ok=True)
    (data_dir / "projects").mkdir(parents=True, exist_ok=True)
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(data_dir),
                "project_db_dir": str(
                    # Deliberately nested inside artifacts for the overlap case:
                    # a real misconfiguration, not a synthetic one.
                    data_dir / "artifacts" / "projects"
                    if overlap
                    else data_dir / "projects"
                ),
            }
        }
    )
    plane = FakePlane(records or [])
    state = SimpleNamespace()
    state.deployment = deployment
    state.control_plane = plane
    state.auth_runtime = FakeRuntime(user_ids)
    state.maintenance = coordinator
    state.usage_sweep = SweepState()
    return FakeApp(state), plane


@pytest.mark.asyncio
async def test_the_lease_is_taken_once_per_account_plus_once_for_the_write(
    tmp_path: Path,
) -> None:
    """Per account, not once for the whole run.

    Holding it for the duration would make a routine account deletion — which
    takes the EXCLUSIVE lease and waits for drain with no timeout — hang for the
    sweep's full length while every mutation on the box 503s, and would make a
    deploy abort rather than wait.
    """

    coordinator = FakeCoordinator()
    app, plane = _app(tmp_path, user_ids=["u1", "u2", "u3"], coordinator=coordinator)

    await run_sweep(app, asyncio.Event())

    assert coordinator.entered == 4, "three accounts plus the final write"
    assert coordinator.exited == 4, "every acquisition released"
    assert plane.written is not None
    assert [row.user_id for row in plane.written] == ["u1", "u2", "u3"]


@pytest.mark.asyncio
async def test_a_transient_refusal_is_retried_and_the_sweep_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deletion or cache purge overlapping the sweep must not destroy it.

    `shared()` raises the same error for a transient exclusive holder as for a
    deploy, so aborting on it would let any routine deletion kill every sweep it
    touched — the very operation the per-account lease exists to unblock.
    """

    monkeypatch.setattr(usage_sweep, "_LEASE_BACKOFF_S", 0.0)
    coordinator = FakeCoordinator(refuse_on={2})
    app, plane = _app(tmp_path, user_ids=["u1", "u2", "u3"], coordinator=coordinator)

    await run_sweep(app, asyncio.Event())

    assert plane.written is not None, "the sweep survived the collision"
    assert [row.user_id for row in plane.written] == ["u1", "u2", "u3"]


@pytest.mark.asyncio
async def test_exhausted_retries_abort_and_leave_the_cache_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skipping the account and writing anyway would be worse than doing nothing:
    `replace_all` drops rows absent from the new set, so a successful-LOOKING
    sweep would silently reset those accounts to "not measured"."""

    monkeypatch.setattr(usage_sweep, "_LEASE_BACKOFF_S", 0.0)
    coordinator = FakeCoordinator(refuse_on=set(range(50)))
    app, plane = _app(tmp_path, user_ids=["u1", "u2"], coordinator=coordinator)

    await run_sweep(app, asyncio.Event())

    assert plane.written is None, "nothing written"
    assert "lease" in (app.state.usage_sweep.status.error or "")


@pytest.mark.asyncio
async def test_a_deploy_aborts_the_sweep_rather_than_outliving_it(
    tmp_path: Path,
) -> None:
    """A cache refresh has no business surviving a deploy window: the switch
    script polls the shared-lease count to zero and DIES on a timeout."""

    coordinator = FakeCoordinator(blocked=True)
    app, plane = _app(tmp_path, user_ids=["u1"], coordinator=coordinator)

    await run_sweep(app, asyncio.Event())

    assert plane.written is None
    assert "deploy" in (app.state.usage_sweep.status.error or "")


@pytest.mark.asyncio
async def test_shutdown_abandons_without_writing(tmp_path: Path) -> None:
    """A partial table would stamp fresh timestamps on accounts nobody measured."""

    app, plane = _app(tmp_path, user_ids=["u1"], coordinator=FakeCoordinator())
    stop = asyncio.Event()
    stop.set()

    await run_sweep(app, stop)

    assert plane.written is None
    assert "shutdown" in (app.state.usage_sweep.status.error or "")


@pytest.mark.asyncio
async def test_overlapping_roots_refuse_rather_than_double_count(
    tmp_path: Path,
) -> None:
    """The columns are NOT NULL, so there is no way to record "I cannot tell".

    Reporting a double-counted figure while `GET /system/storage` one click away
    declines for the same reason would be two pages disagreeing about one disk.
    """

    app, plane = _app(
        tmp_path, user_ids=["u1"], coordinator=FakeCoordinator(), overlap=True
    )

    await run_sweep(app, asyncio.Event())

    assert plane.written is None
    assert "overlap" in (app.state.usage_sweep.status.error or "")


@pytest.mark.asyncio
async def test_measured_bytes_are_split_by_where_they_live(tmp_path: Path) -> None:
    """So an administrator can tell "uploaded one huge file" from "runs a lot of
    analyses" — the two call for different conversations."""

    project_id = "11111111-1111-4111-8111-111111111111"
    app, plane = _app(
        tmp_path,
        user_ids=["u1"],
        records=[_Record(project_id, "u1")],
        coordinator=FakeCoordinator(),
    )
    storage = app.state.deployment.storage
    (Path(storage.project_db_dir) / project_id).mkdir(parents=True)
    (Path(storage.project_db_dir) / project_id / "project.duckdb").write_bytes(
        b"x" * 10
    )
    artifacts = Path(storage.data_dir) / "artifacts" / project_id
    artifacts.mkdir(parents=True)
    (artifacts / "report.json").write_bytes(b"y" * 5)

    await run_sweep(app, asyncio.Event())

    assert plane.written is not None
    row = plane.written[0]
    assert row.project_data_bytes == 10
    assert row.artifacts_bytes == 5
    assert row.total_bytes == 15
    assert row.uploads_bytes == 0, "no uploads sandbox is configured by default"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["idle", "queued", "active"])
async def test_lifespan_shutdown_joins_sweep_without_starting_work(
    monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    from contextlib import ExitStack
    from unittest.mock import AsyncMock, Mock

    from fastapi import FastAPI

    from ghsci.api import lifespan
    from ghsci.assets import impact

    app = FastAPI()
    app.state.resources = ExitStack()
    app.state.deletion_reconciler = Mock(on_startup=Mock(return_value=0))
    state = app.state.usage_sweep = SweepState()
    waiting = asyncio.Event()
    wait = state.requested.wait

    async def signal_wait() -> bool:
        waiting.set()
        return await wait()

    monkeypatch.setattr(state.requested, "wait", signal_wait)
    monkeypatch.setattr(lifespan, "_converge_at_startup", AsyncMock())
    monkeypatch.setattr(lifespan, "_fill_region_thumbnails", AsyncMock())
    monkeypatch.setattr(impact, "warm_code_identities", Mock())
    started = asyncio.Event()

    async def active_sweep(app: FastAPI, stop: asyncio.Event) -> None:
        started.set()
        await stop.wait()

    sweep = AsyncMock(side_effect=active_sweep)
    monkeypatch.setattr(usage_sweep, "run_sweep", sweep)
    context = lifespan.build_lifespan(
        deployment=DeploymentConfig(), backend=Mock(), auth_store=None
    )
    async with asyncio.timeout(1):
        async with context(app):
            await waiting.wait()
            if phase != "idle":
                state.status.running = True
                state.requested.set()
                if phase == "active":
                    await started.wait()
    assert sweep.await_count == int(phase == "active")
    if phase == "queued":
        assert state.status.error == "interrupted by shutdown"
    assert not state.status.running
    assert not state.requested.is_set()
