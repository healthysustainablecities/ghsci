"""Tier 2 — schema-parity guard.

The committed JSON Schema is the contract that frontends + the YAML
validator depend on. Drift requires an explicit baseline update so the
break is visible at PR time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ghsci.settings import ProjectConfig

_BASELINE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "project_config_schema_baseline.json"
)


@pytest.mark.unit
def test_project_config_schema_matches_baseline() -> None:
    live = json.dumps(ProjectConfig.model_json_schema(), indent=2, sort_keys=True)
    baseline = _BASELINE.read_text().rstrip("\n")
    assert live == baseline, (
        "ProjectConfig JSON Schema diverged from the committed baseline. "
        "If the change is intentional, regenerate with:\n"
        "  python -c 'import json; from ghsci.settings import ProjectConfig; "
        "print(json.dumps(ProjectConfig.model_json_schema(), indent=2, "
        "sort_keys=True))' > tests/fixtures/project_config_schema_baseline.json"
    )
