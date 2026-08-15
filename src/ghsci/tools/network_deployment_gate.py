"""Local release-qualification gate for the street-network worker envelope.

The gate is deliberately a Python CLI over local host state. It does not need a
metrics server, feature-flag service, database, credentials, or network access.
It emits stable JSON suitable for archiving with a release:

    python -m ghsci.tools.network_deployment_gate preflight
    python -m ghsci.tools.network_deployment_gate recovery-drill

Environment-backed ``DeploymentConfig`` remains the configuration authority.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import psutil

from ghsci.auth.env import add_env_file_argument, load_cli_context
from ghsci.orchestration.resource_budget import (
    available_storage_bytes,
    effective_apply_capacity,
    memory_capacity,
    scratch_capacity,
)
from ghsci.settings import DeploymentConfig

ROME_OBSERVED_PEAK_BYTES = 6_635_438_080
DEFAULT_MIN_HEADROOM = 1.5
_MODULE = "ghsci.tools.network_deployment_gate"


@dataclass(frozen=True)
class GateCheck:
    name: str
    status: Literal["pass", "warn", "fail"]
    observed: Any
    required: Any
    detail: str


def _check(
    name: str,
    condition: bool,
    *,
    observed: Any,
    required: Any,
    detail: str,
) -> GateCheck:
    return GateCheck(
        name=name,
        status="pass" if condition else "fail",
        observed=observed,
        required=required,
        detail=detail,
    )


def evaluate_preflight(
    deployment: DeploymentConfig,
    *,
    total_memory_bytes: int,
    scratch_free_bytes: int,
    observed_peak_bytes: int = ROME_OBSERVED_PEAK_BYTES,
    min_headroom: float = DEFAULT_MIN_HEADROOM,
) -> dict[str, Any]:
    """Evaluate deployment safety from explicit, independently testable inputs."""
    executor = deployment.executor
    capacity = effective_apply_capacity(
        configured_max=executor.max_concurrent_applies,
        total_memory_bytes=total_memory_bytes,
        reserve_bytes=executor.host_memory_reserve_bytes,
        worker_limit_bytes=executor.worker_memory_limit_bytes,
        scratch_free_bytes=scratch_free_bytes,
        worker_scratch_limit_bytes=executor.worker_scratch_limit_bytes,
    )
    ram_capacity = memory_capacity(
        total_memory_bytes=total_memory_bytes,
        reserve_bytes=executor.host_memory_reserve_bytes,
        worker_limit_bytes=executor.worker_memory_limit_bytes,
    )
    disk_capacity = scratch_capacity(
        free_bytes=scratch_free_bytes,
        worker_limit_bytes=executor.worker_scratch_limit_bytes,
    )
    headroom = (
        executor.worker_memory_limit_bytes / observed_peak_bytes
        if observed_peak_bytes > 0
        else 0.0
    )
    checks = [
        _check(
            "subprocess_isolation",
            executor.apply_in_subprocess,
            observed=executor.apply_in_subprocess,
            required=True,
            detail="Native geospatial work must not share the API process.",
        ),
        _check(
            "run_timeout",
            executor.run_timeout_s > 0,
            observed=executor.run_timeout_s,
            required="> 0 seconds",
            detail="A wedged worker needs an enforceable outer deadline.",
        ),
        _check(
            "worker_memory_enforced",
            executor.worker_memory_limit_bytes > 0,
            observed=executor.worker_memory_limit_bytes,
            required="> 0 bytes",
            detail="Zero disables process-tree memory enforcement.",
        ),
        _check(
            "worker_memory_headroom",
            executor.worker_memory_limit_bytes > 0 and headroom >= min_headroom,
            observed=round(headroom, 3),
            required=f">= {min_headroom:.3f}x observed peak",
            detail=(
                f"Observed reference peak is {observed_peak_bytes} bytes; "
                "the limit must absorb real end-to-end variance."
            ),
        ),
        _check(
            "memory_apply_capacity",
            ram_capacity is not None and ram_capacity >= 1,
            observed=ram_capacity,
            required=">= 1 worker",
            detail="Installed RAM minus the API/OS reserve must fit one worker.",
        ),
        _check(
            "worker_scratch_enforced",
            executor.worker_scratch_limit_bytes > 0,
            observed=executor.worker_scratch_limit_bytes,
            required="> 0 bytes",
            detail="Zero disables allocated scratch enforcement.",
        ),
        _check(
            "scratch_apply_capacity",
            disk_capacity is not None and disk_capacity >= 1,
            observed=disk_capacity,
            required=">= 1 worker",
            detail=(
                f"Free data-volume space ({scratch_free_bytes} bytes) must fit a "
                f"complete {executor.worker_scratch_limit_bytes}-byte allowance."
            ),
        ),
        _check(
            "effective_apply_capacity",
            capacity >= 1,
            observed=capacity,
            required=">= 1 worker",
            detail="The strictest operator, RAM, and disk limit governs admission.",
        ),
    ]
    rollout = executor.network_backend_rollout_mode
    invalid_canary = rollout == "canary" and not (
        1 <= executor.network_backend_canary_percent <= 99
    )
    checks.append(
        GateCheck(
            name="network_rollout_mode",
            status=(
                "fail"
                if invalid_canary
                else (
                    "warn" if rollout in {"configured", "legacy_osmnx_xml"} else "pass"
                )
            ),
            observed={
                "mode": rollout,
                "canary_percent": executor.network_backend_canary_percent,
            },
            required="reviewed operator intent",
            detail=(
                "Canary mode requires a percentage from 1 through 99."
                if invalid_canary
                else (
                    "Legacy/configured is safe but does not prove a columnar canary."
                    if rollout in {"configured", "legacy_osmnx_xml"}
                    else "Columnar rollout is explicitly selected."
                )
            ),
        )
    )
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "verdict": "fail" if any(item.status == "fail" for item in checks) else "pass",
        "host": {
            "total_memory_bytes": total_memory_bytes,
            "scratch_free_bytes": scratch_free_bytes,
            "memory_derived_capacity": ram_capacity,
            "scratch_derived_capacity": disk_capacity,
            "effective_apply_capacity": capacity,
        },
        "reference": {
            "observed_peak_bytes": observed_peak_bytes,
            "minimum_headroom": min_headroom,
        },
        "checks": [asdict(item) for item in checks],
    }


def run_preflight(args: argparse.Namespace) -> int:
    context = load_cli_context(args.env_file)
    deployment = context.deployment
    scratch = Path(args.scratch_dir or deployment.storage.data_dir / "scratch")
    result = evaluate_preflight(
        deployment,
        total_memory_bytes=int(psutil.virtual_memory().total),
        scratch_free_bytes=available_storage_bytes(scratch),
        observed_peak_bytes=args.observed_peak_bytes,
        min_headroom=args.min_headroom,
    )
    result["host"]["scratch_probe"] = str(scratch)
    result["configuration"] = (
        str(context.env_file) if context.env_file is not None else "environment only"
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verdict"] == "pass" else 2


def _drill_child() -> int:
    from ghsci.orchestration.worker import _install_parent_death_watch

    _install_parent_death_watch()
    while True:
        time.sleep(1)


def _drill_parent(pid_file: Path) -> int:
    life_r, life_w = os.pipe()
    env = dict(os.environ)
    env["GHSCI_PARENT_LIVENESS_FD"] = str(life_r)
    child = subprocess.Popen(
        [sys.executable, "-m", _MODULE, "_drill-child"],
        pass_fds=(life_r,),
        env=env,
        start_new_session=True,
    )
    os.close(life_r)
    pid_file.write_text(f"{child.pid},{psutil.Process(child.pid).create_time()}")
    try:
        while True:
            time.sleep(1)
    finally:
        os.close(life_w)


def _same_process_alive(pid: int, create_time: float) -> bool:
    try:
        proc = psutil.Process(pid)
        return bool(proc.is_running() and proc.create_time() == create_time)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def run_recovery_drill(args: argparse.Namespace) -> int:
    """Hard-kill a disposable parent and prove its real watchdog child exits."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="ghsci-network-drill-") as tmp:
        pid_file = Path(tmp) / "worker.pid"
        parent = subprocess.Popen(
            [sys.executable, "-m", _MODULE, "_drill-parent", str(pid_file)],
            start_new_session=True,
        )
        child_pid: int | None = None
        child_created = 0.0
        try:
            deadline = time.monotonic() + args.timeout
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not pid_file.exists():
                raise RuntimeError("disposable worker did not start")
            raw_pid, raw_created = pid_file.read_text().split(",", maxsplit=1)
            child_pid, child_created = int(raw_pid), float(raw_created)
            if not _same_process_alive(child_pid, child_created):
                raise RuntimeError("disposable worker exited before parent-death test")
            os.kill(parent.pid, signal.SIGKILL)
            parent.wait(timeout=args.timeout)
            deadline = time.monotonic() + args.timeout
            while (
                _same_process_alive(child_pid, child_created)
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            passed = not _same_process_alive(child_pid, child_created)
            result = {
                "schema_version": 1,
                "verdict": "pass" if passed else "fail",
                "parent_exit_code": parent.returncode,
                "worker_orphaned": not passed,
                "elapsed_s": round(time.monotonic() - started, 3),
            }
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if passed else 2
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=5)
            if child_pid is not None and _same_process_alive(child_pid, child_created):
                try:
                    os.killpg(os.getpgid(child_pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    preflight = sub.add_parser("preflight", help="evaluate local host safety")
    add_env_file_argument(preflight)
    preflight.add_argument("--scratch-dir", type=Path)
    preflight.add_argument(
        "--observed-peak-bytes", type=_positive_int, default=ROME_OBSERVED_PEAK_BYTES
    )
    preflight.add_argument(
        "--min-headroom", type=_positive_float, default=DEFAULT_MIN_HEADROOM
    )
    preflight.set_defaults(func=run_preflight)
    drill = sub.add_parser("recovery-drill", help="prove parent-death cleanup")
    drill.add_argument("--timeout", type=_positive_float, default=8.0)
    drill.set_defaults(func=run_recovery_drill)
    parent = sub.add_parser("_drill-parent", help=argparse.SUPPRESS)
    parent.add_argument("pid_file", type=Path)
    parent.set_defaults(func=lambda ns: _drill_parent(ns.pid_file))
    child = sub.add_parser("_drill-child", help=argparse.SUPPRESS)
    child.set_defaults(func=lambda _ns: _drill_child())
    return parser


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
