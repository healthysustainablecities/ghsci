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


def test_the_frontend_gate_runs_in_the_whole_tree() -> None:
    # $R/web is svelte/ alone. A frontend test that reads outside it (the
    # defaults contract test reads tests/fixtures/) fails there and nowhere else:
    # the first deploy of this gate stopped on exactly that.
    script = _RELEASE_SH.read_text()
    gate = script.index("npm run check")
    copy = script.rindex('cp -a "$R/source" "$GATE_DIR/source"', 0, gate)
    assert 'cd "$GATE_DIR/source/svelte"' in script[copy:gate]


def test_the_browser_suite_shares_ci_s_lock() -> None:
    # CI runs the same browser-mode suite on this box; two at once collide.
    # A directory, not a file: two users share it (see release.sh step 9).
    lock = "flock /tmp/ghsci-browser-suites.lockdir npx vitest run"
    workflow = _RELEASE_SH.parents[1] / ".github" / "workflows" / "frontend.yml"
    assert lock in _RELEASE_SH.read_text()
    assert lock in workflow.read_text()


def test_the_shipped_build_is_held_to_the_enforced_bundle_budgets() -> None:
    # CI compares head against the merge base; the box has no base build, so it
    # judges the absolute budgets, on the build it is about to ship.
    script = _RELEASE_SH.read_text()
    build = script.index("npm run build")
    profile = script.index("node scripts/profile-bundle.mjs", build)
    budget = script.index("node scripts/bundle-budget.mjs --head", profile)
    digest = script.index("digesting the frontend")
    assert build < profile < budget < digest
    assert "--base" not in script[budget:digest]
