from __future__ import annotations

import importlib.util
import stat
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "migrate_host_env.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migrate_host_env", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_exact_retired_defaults_are_upgraded_atomically(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES=12884901888\n"
        'GHSCI_EXECUTOR__WORKER_SCRATCH_LIMIT_BYTES="21474836480" # old default\n'
        "GHSCI_AUTH__MODE=enforced\n"
    )
    env.chmod(0o640)

    changed = _module().migrate_host_env(env)

    assert changed == [
        "GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES",
        "GHSCI_EXECUTOR__WORKER_SCRATCH_LIMIT_BYTES",
    ]
    assert env.read_text() == (
        "GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES=25769803776\n"
        'GHSCI_EXECUTOR__WORKER_SCRATCH_LIMIT_BYTES="42949672960" # old default\n'
        "GHSCI_AUTH__MODE=enforced\n"
    )
    assert stat.S_IMODE(env.stat().st_mode) == 0o640


def test_operator_values_and_absent_settings_are_untouched(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    original = (
        "GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES=34359738368\n"
        "GHSCI_AUTH__MODE=enforced\n"
    )
    env.write_text(original)

    assert _module().migrate_host_env(env) == []
    assert env.read_text() == original


def test_migration_is_idempotent(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES=12884901888\n")
    module = _module()

    assert module.migrate_host_env(env)
    first = env.read_bytes()
    assert module.migrate_host_env(env) == []
    assert env.read_bytes() == first


def test_missing_env_is_a_noop(tmp_path: Path) -> None:
    assert _module().migrate_host_env(tmp_path / "missing.env") == []
