from __future__ import annotations

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.tools.network_deployment_gate import evaluate_preflight

pytestmark = pytest.mark.unit
GIB = 1024**3


def _evaluate(config: DeploymentConfig, *, ram: int = 64 * GIB, disk: int = 96 * GIB):
    """A host sized for the shipped envelope, which is what the gate checks.

    Doubling the per-worker ceilings doubles the host needed for the same
    concurrency — admission divides RAM and free scratch by them — so this
    fixture grew with them rather than the assertions shrinking to match.
    """

    return evaluate_preflight(
        config,
        total_memory_bytes=ram,
        scratch_free_bytes=disk,
        observed_peak_bytes=6 * GIB,
        min_headroom=1.5,
    )


def test_default_envelope_passes_on_a_sized_host() -> None:
    result = _evaluate(DeploymentConfig())
    assert result["verdict"] == "pass"
    assert result["host"]["effective_apply_capacity"] == 2
    assert {check["status"] for check in result["checks"]} <= {"pass", "warn"}


@pytest.mark.parametrize(
    ("executor", "failed_check"),
    [
        ({"apply_in_subprocess": False}, "subprocess_isolation"),
        ({"run_timeout_s": 0}, "run_timeout"),
        ({"worker_memory_limit_bytes": 0}, "worker_memory_enforced"),
        ({"worker_memory_limit_bytes": 8 * GIB}, "worker_memory_headroom"),
        ({"worker_scratch_limit_bytes": 0}, "worker_scratch_enforced"),
    ],
)
def test_unsafe_executor_settings_fail_closed(
    executor: dict[str, object], failed_check: str
) -> None:
    result = _evaluate(DeploymentConfig(executor=executor))
    assert result["verdict"] == "fail"
    failed = {item["name"] for item in result["checks"] if item["status"] == "fail"}
    assert failed_check in failed


def test_host_and_disk_capacity_each_fail_closed() -> None:
    config = DeploymentConfig()
    no_ram = _evaluate(config, ram=25 * GIB)
    assert no_ram["host"]["effective_apply_capacity"] == 0
    assert no_ram["verdict"] == "fail"

    no_disk = _evaluate(config, disk=39 * GIB)
    assert no_disk["verdict"] == "fail"
    assert any(
        item["name"] == "scratch_apply_capacity" and item["status"] == "fail"
        for item in no_disk["checks"]
    )


def test_explicit_columnar_rollout_is_recorded_as_pass() -> None:
    config = DeploymentConfig(executor={"network_backend_rollout_mode": "columnar_v1"})
    result = _evaluate(config)
    rollout = next(
        item for item in result["checks"] if item["name"] == "network_rollout_mode"
    )
    assert rollout["status"] == "pass"
    assert rollout["observed"]["mode"] == "columnar_v1"


def test_unforced_rollout_modes_warn_but_do_not_fail() -> None:
    """`configured` (and the legacy force) are safe operator choices — the
    gate flags them as unproven for a columnar deployment, nothing more."""
    for mode in ("configured", "legacy_osmnx_xml"):
        config = DeploymentConfig(executor={"network_backend_rollout_mode": mode})
        rollout = next(
            item
            for item in _evaluate(config)["checks"]
            if item["name"] == "network_rollout_mode"
        )
        assert rollout["status"] == "warn"
