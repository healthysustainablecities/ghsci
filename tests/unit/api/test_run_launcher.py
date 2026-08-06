"""Tier 2 — ``should_use_worker`` kind-aware execution decision.

The single chokepoint that decides subprocess-vs-in-process per run kind: ingest
(apply) runs in a crash-isolated subprocess; indicator/report COMPUTES run
in-process so the API can read the per-project DuckDB concurrently (MVCC) — i.e.
the Explore map stays readable while indicators compute.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ghsci.api.run_launcher import should_use_worker


def _deployment(apply_in_subprocess: bool) -> SimpleNamespace:
    return SimpleNamespace(
        executor=SimpleNamespace(apply_in_subprocess=apply_in_subprocess)
    )


@pytest.mark.unit
def test_ingest_uses_subprocess_computes_run_in_process() -> None:
    dep = _deployment(True)  # production default
    # Ingest → subprocess (heavy/crash-prone native stack, isolated).
    assert should_use_worker(dep, run_kind="data_preparation") is True
    assert should_use_worker(dep, run_kind="partial_data_preparation") is True
    # Computes → in-process, so the API serves project-DB reads via MVCC while they
    # run (a subprocess would hold an exclusive cross-process lock and blank the map).
    assert should_use_worker(dep, run_kind="indicator_computation") is False
    assert should_use_worker(dep, run_kind="report_generation") is False


@pytest.mark.unit
def test_in_process_when_flag_off_or_no_deployment() -> None:
    # No deployment (a test app with no bound deployment) → always in-process.
    assert should_use_worker(None, run_kind="data_preparation") is False
    # apply_in_subprocess opt-out → in-process even for ingest.
    assert should_use_worker(_deployment(False), run_kind="data_preparation") is False
