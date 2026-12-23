"""Loop-safety guard: no ``async`` handler/dependency may call synchronous DuckDB
directly on the event loop.

This is the static counterpart to the runtime responsiveness tests. The incident
(2026-07-13) was a synchronous DuckDB call running on the single event loop while
it held the process-wide lock — wedging every request. The fix routes every such
call through the app-owned ``DbExecutionGate`` (``gate.run(closure)``), i.e. the
DB work lives inside a nested ``def``/``lambda`` that runs on a worker thread.

This test parses ``ghsci.api`` and fails if a known synchronous-DB entrypoint is
called *directly* in an ``async`` body (outside any nested ``def``/``lambda``
closure). It guards the KNOWN forbidden call shapes — it is a tripwire for the
obvious regression, not a proof of total absence.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

pytestmark = [pytest.mark.unit]

# Bare-name sync-DB entrypoints (module-level helpers that open/read the DB).
_SYNC_DB_NAMES = {
    "open_project_backend_or_404",
    "open_readable_project_backend",
    "open_project_backend",
    "audit_curated_integrity",
    "repair_curated_integrity",
    "build_layers_manifest",
    "materialized_manifest",
    "resolve_current_map_generation",
    "generation_was_built",
    "published_snapshot",
    "published_generation",
    # Not a database read, but as slow: it validates a whole project.
    "project_config_from_stored_json",
}
# Attribute-call roots that are DB-backed repos/services.
_DB_ATTR_ROOTS = {
    "backend",
    "project_backend",
    "repo",
    "analysis_service",
    "analysis_state",
    # Identity tier (21_MULTI_USER.md §4.2): SQLite reads + Argon2 belong in
    # sync `def` handlers/dependencies; an async def touching these is the
    # exact mistake this scanner exists to catch.
    "auth_runtime",
    "runtime",
}

_API_DIR = pathlib.Path(__file__).resolve().parents[2] / "src" / "ghsci" / "api"


def _attr_root(node: ast.expr) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _violations(tree: ast.AST, path: pathlib.Path) -> list[str]:
    out: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        # A nested def/lambda body runs off the loop (it's what gate.run executes),
        # so calls inside it are safe. Collect their line spans.
        safe: list[tuple[int, int]] = []
        for sub in ast.walk(fn):
            if sub is fn:
                continue
            if isinstance(sub, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                safe.append((sub.lineno, sub.end_lineno or sub.lineno))

        for call in ast.walk(fn):
            if not isinstance(call, ast.Call):
                continue
            if any(a <= call.lineno <= b for a, b in safe):
                continue  # inside a def/lambda closure → runs off the loop, OK
            f = call.func
            if isinstance(f, ast.Name) and f.id in _SYNC_DB_NAMES:
                out.append(f"{path}:{call.lineno}: {f.id}() direct in async {fn.name}")
            elif isinstance(f, ast.Attribute) and _attr_root(f) in _DB_ATTR_ROOTS:
                out.append(
                    f"{path}:{call.lineno}: {_attr_root(f)}.{f.attr}() "
                    f"direct in async {fn.name}"
                )
    return out


def test_no_sync_db_call_on_the_event_loop() -> None:
    found: list[str] = []
    for path in _API_DIR.rglob("*.py"):
        found += _violations(ast.parse(path.read_text()), path)
    assert not found, (
        "sync DuckDB on the event loop — wrap in gate.run(closure):\n"
        + "\n".join(found)
    )
