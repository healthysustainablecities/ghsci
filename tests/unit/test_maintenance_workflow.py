"""Static safety contract for destructive production maintenance."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_WORKFLOW = (
    Path(__file__).resolve().parents[2] / ".github" / "workflows" / "maintenance.yml"
)


@pytest.fixture(scope="module")
def body() -> str:
    return _WORKFLOW.read_text()


def test_reset_is_manual_and_requires_exact_confirmation(body: str) -> None:
    assert "workflow_dispatch:" in body
    assert '[ "$CONFIRMATION" = "RESET" ]' in body
    assert "reset-db.sh --yes" in body


def test_reset_serializes_with_deployments(body: str) -> None:
    assert "group: deploy-hpc4ai" in body
    assert "cancel-in-progress: false" in body


def test_workflow_has_no_checkout_or_arbitrary_command_input(body: str) -> None:
    assert "actions/checkout" not in body
    assert "${{ inputs.operation }}" in body
    assert "${{ inputs.confirmation }}" in body
    assert "run: ${{" not in body
