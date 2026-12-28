"""Tier 2 — deploy/*.py runs on the HOST's python3, which is 3.10 on hpc4ai.

Root runs these with the system interpreter, from deploy scripts it extracted
from git itself (deploy.sh's builder copy) — never from a release venv a less
privileged user built. The package requires 3.12 and CI runs 3.12, so nothing
else would notice a 3.11+ construct until a deploy, a restore drill or the
backup install failed on the box. Grammar is checked by the parser at 3.10;
the standard-library additions most likely to slip in are checked by name.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
_SCRIPTS = sorted(_DEPLOY.glob("*.py"))

#: 3.11+ standard library a 3.10 interpreter does not have, as (module, name).
_NEWER = {
    ("datetime", "UTC"),
    ("typing", "Self"),
    ("typing", "LiteralString"),
    ("enum", "StrEnum"),
    ("tomllib", None),
}


def _newer_uses(tree: ast.AST) -> list[str]:
    """Code, not prose: an AST walk never matches a comment that names one."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if (node.module, alias.name) in _NEWER or (node.module, None) in _NEWER:
                    found.append(f"from {node.module} import {alias.name}")
        elif isinstance(node, ast.Import):
            found += [
                f"import {a.name}" for a in node.names if (a.name, None) in _NEWER
            ]
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if (node.value.id, node.attr) in _NEWER:
                found.append(f"{node.value.id}.{node.attr}")
        elif type(node).__name__ == "TryStar":
            found.append("except*")
    return found


def test_there_are_deploy_scripts_to_check() -> None:
    names = {path.name for path in _SCRIPTS}
    assert {"migration_lint.py", "backup_config.py", "restore_drill.py"} <= names


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.name)
def test_the_grammar_is_python_3_10(script: Path) -> None:
    ast.parse(script.read_text(), filename=str(script), feature_version=(3, 10))


@pytest.mark.parametrize("script", _SCRIPTS, ids=lambda p: p.name)
def test_nothing_newer_than_3_10_from_the_standard_library(script: Path) -> None:
    assert _newer_uses(ast.parse(script.read_text())) == []


def test_the_check_would_catch_one() -> None:
    sample = "from datetime import UTC\nimport datetime\nx = datetime.UTC\n"
    assert _newer_uses(ast.parse(sample)) == [
        "from datetime import UTC",
        "datetime.UTC",
    ]


@pytest.mark.parametrize(
    ("script", "inline"),
    [
        ("deploy.sh", r"python3 -I -c '\n(.*?)'\)"),  # the hold message
        ("switch.sh", r"python3 -I - .*?<<'PY'.*?\n(.*?)\nPY\n"),  # the hash check
    ],
)
def test_inline_python_in_the_shell_scripts_is_3_10_too(
    script: str, inline: str
) -> None:
    blocks = re.findall(inline, (_DEPLOY / script).read_text(), re.S)
    assert blocks, f"the inline Python of {script} moved; point this test at it"
    for block in blocks:
        ast.parse(block, feature_version=(3, 10))
        assert _newer_uses(ast.parse(block)) == []
