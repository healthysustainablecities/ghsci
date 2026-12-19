"""Tier 5 — no e2e or integration module may disable itself wholesale.

A module-level `pytestmark = pytest.mark.skip` is how a hundred Tier-5 tests
went dark at once and stayed that way: the suite still reported green, the
skipped count was the only signal, and tests that had nothing to do with the
reason for the skip went with them.

Per-test skips stay legal — a case genuinely waiting on something absent should
say so, next to itself, where the next person to read it will see it. What is
refused here is the blanket form, which hides how many tests it took down and
why each of them qualified.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.e2e

_TESTS = Path(__file__).parents[1]


def _is_skip(node: ast.AST) -> bool:
    """`pytest.mark.skip` / `pytest.skip`, called or not; `skipif` is per-reason."""
    if isinstance(node, ast.Call):
        node = node.func
    return isinstance(node, ast.Attribute) and node.attr == "skip"


def _skips_wholesale(tree: ast.Module) -> bool:
    """Module level only: an indented skip is inside a class or function."""
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets
        ):
            if any(_is_skip(n) for n in ast.walk(stmt.value)):
                return True
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and _is_skip(stmt.value)
            and any(k.arg == "allow_module_level" for k in stmt.value.keywords)
        ):
            return True
    return False


def test_no_module_is_skipped_wholesale() -> None:
    offenders = sorted(
        str(path.relative_to(_TESTS))
        for tier in ("e2e", "integration")
        for path in (_TESTS / tier).rglob("*.py")
        if _skips_wholesale(ast.parse(path.read_text()))
    )

    assert not offenders, (
        "these modules skip themselves entirely: "
        + ", ".join(offenders)
        + ". Skip the individual tests that are blocked, each with its own "
        "reason, so the count and the cause stay visible."
    )


@pytest.mark.parametrize(
    ("source", "wholesale"),
    [
        ("pytestmark = pytest.mark.skip(reason='x')", True),
        ("pytestmark = [\n    pytest.mark.e2e,\n    pytest.mark.skip,\n]", True),
        ("pytest.skip('x', allow_module_level=True)", True),
        ("pytestmark = pytest.mark.skipif(True, reason='x')", False),
        ("pytestmark = pytest.mark.e2e", False),
        ("def test_a():\n    pytest.skip('blocked')", False),
    ],
)
def test_the_check_sees_every_blanket_form(source: str, wholesale: bool) -> None:
    assert _skips_wholesale(ast.parse(source)) is wholesale
