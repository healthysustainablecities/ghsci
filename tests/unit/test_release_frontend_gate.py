"""The deploy box runs the frontend's own gate before it builds the frontend.

``deploy.yml`` waits on the Python CI only, so without this step a frontend that
failed ``frontend.yml`` (or never ran it) would build and switch in. The gate
lives in ``deploy/release.sh`` because a gate that lives only in CI is off
exactly when CI is.
"""

from __future__ import annotations

from pathlib import Path

_RELEASE_SH = Path(__file__).resolve().parents[2] / "deploy" / "release.sh"


def test_the_frontend_gates_run_before_the_frontend_is_built() -> None:
    script = _RELEASE_SH.read_text()
    build = script.index("npm run build")
    previous = script.index("npm ci --no-audit --no-fund")
    for gate in ("npm run check", "npm run lint", "npx vitest run"):
        assert gate in script, f"release.sh no longer runs `{gate}`"
        position = script.index(gate)
        assert previous < position < build, (
            f"`{gate}` must run after `npm ci` and before `npm run build`, "
            "in the order check, lint, vitest"
        )
        previous = position


def test_the_browser_suite_shares_ci_s_lock() -> None:
    # CI runs the same browser-mode suite on this box; two at once collide.
    lock = "flock /tmp/ghsci-browser-suites.lock npx vitest run"
    workflow = _RELEASE_SH.parents[1] / ".github" / "workflows" / "frontend.yml"
    assert lock in _RELEASE_SH.read_text()
    assert lock in workflow.read_text()
