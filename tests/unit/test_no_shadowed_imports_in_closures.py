"""Tier 2 — a function-local import must not shadow a module-level one when
that function also defines closures.

This is a real outage, not a style rule. ``api/app.py`` imported ``logging``
at module level, and ``create_app_from_deployment`` re-imported it inside
``if "*" in cors_settings.allow_origins:``. That lone statement makes
``logging`` **function-local for the whole factory** — Python decides scope
statically, not by execution — and the branch is false on every sane
deployment, so the name is never bound. ``_lifespan``, a closure defined in
that same function, therefore raised ``NameError`` from every one of its error
handlers instead of logging.

It stayed invisible while those handlers never ran. Then the periodic identity
sweep landed, its first failure hit the broken handler, the exception escaped
the ``TaskGroup``, the lifespan unwound, and teardown closed the identity
store — so authentication answered 503 to every request, permanently, roughly
fifteen minutes after each start. Health stayed green throughout.

Scoped to the shape that actually bites: a shadowing import inside a function
that also defines a nested function. A lazy re-import in a leaf function is a
redundancy, not a trap, and failing the build on those would be noise.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "ghsci"


def _module_level_imports(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names |= {(a.asname or a.name.split(".")[0]) for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names |= {(a.asname or a.name) for a in node.names}
    return names


def _imported_names(node: ast.stmt) -> set[str]:
    if isinstance(node, ast.Import):
        return {(a.asname or a.name.split(".")[0]) for a in node.names}
    if isinstance(node, ast.ImportFrom):
        return {(a.asname or a.name) for a in node.names}
    return set()


def _defines_a_closure(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(inner, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
        and inner is not func
        for inner in ast.walk(func)
    )


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top_level = _module_level_imports(tree)
    found: list[str] = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not _defines_a_closure(func):
            continue
        for inner in ast.walk(func):
            if not isinstance(inner, ast.Import | ast.ImportFrom):
                continue
            for name in sorted(_imported_names(inner) & top_level):
                found.append(
                    f"{path.relative_to(SOURCE_ROOT.parent.parent)}:{inner.lineno}: "
                    f"{func.name}() re-imports {name!r}, which is already imported "
                    "at module level — this makes the name function-local and "
                    "unbound in every closure defined here"
                )
    return found


def test_no_function_local_import_shadows_a_module_import_beside_a_closure() -> None:
    offences = sorted(
        offence for path in SOURCE_ROOT.rglob("*.py") for offence in _offences(path)
    )

    assert not offences, "\n".join(["shadowed imports inside closures:", *offences])
