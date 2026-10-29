"""Worker identity has an explicit job lifetime, including failure and callbacks."""

import io
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ghsci.orchestration import worker
from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.principal import acting_as, current_principal
from ghsci.workflow.launchers import _dispatch_in_background


@pytest.mark.parametrize("crashes", [False, True])
def test_worker_main_binds_and_restores_its_job_principal(monkeypatch, crashes):
    owner, caller = str(uuid4()), str(uuid4())
    job = WorkerJob(
        run_id=uuid4(),
        project_id=uuid4(),
        config_snapshot_id=uuid4(),
        principal_id=owner,
        config_json="{}",
        deployment_json="{}",
        scratch_dir="unused",
        code_version="test",
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(job.model_dump_json()))
    monkeypatch.setenv("GHSCI_PROCESS_ROLE", "worker")
    monkeypatch.setattr(worker, "_install_parent_death_watch", lambda: None)

    def run(received):
        assert received.principal_id == owner
        assert current_principal() == owner
        if crashes:
            raise RuntimeError("test failure")
        return 7

    monkeypatch.setattr(worker, "_run_job", run)
    with acting_as(caller):
        if crashes:
            with pytest.raises(RuntimeError, match="test failure"):
                worker.main()
        else:
            assert worker.main() == 7
        assert current_principal() == caller


def test_inprocess_dispatch_keeps_the_owner_after_launch_context_exits():
    owner, caller = str(uuid4()), str(uuid4())
    callbacks, observed = [], []
    supervisor = SimpleNamespace(
        submit_in_process=lambda phase, run, **kwargs: callbacks.append(run)
    )
    request = SimpleNamespace(
        phase=SimpleNamespace(id="phase", phase_key="report_generation"),
        workflow=SimpleNamespace(id="workflow"),
    )
    orchestrator = SimpleNamespace(
        dispatch=lambda: observed.append(current_principal())
    )
    with acting_as(owner):
        _dispatch_in_background(supervisor, orchestrator, request)
    with acting_as(caller):
        callbacks[0]()
        assert current_principal() == caller
    assert observed == [owner]


def test_progress_reader_binds_owner_and_restores_context(monkeypatch):
    from ghsci.orchestration.worker_runner import WorkerHandle

    owner, caller = str(uuid4()), str(uuid4())
    # No process/pipe is needed to test the reader's context boundary.
    handle = object.__new__(WorkerHandle)
    handle._principal_id = owner
    observed = []
    monkeypatch.setattr(
        handle, "_read_until_eof", lambda: observed.append(current_principal())
    )
    with acting_as(caller):
        handle._run()
        assert current_principal() == caller
    assert observed == [owner]
