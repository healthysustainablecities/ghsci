# Indicator engine rationalization: implementation plan (2026-11-06)

**Design:** `docs/INDICATOR_PIPELINE_REDESIGN_2026-11-06.md`, version 4: version 3 (approved
2026-11-06 after two independent reviews) plus a simplicity pass that changes mechanisms, not
decisions (design §11.2).

**Goal of this plan:**
- deliver stages S0a (reference values) and S1 (defects) in full detail, and S0b as tasks with
  outcomes;
- fix the entry and exit criteria of S2–S14. Each later stage gets its own detailed plan just
  before it starts, written against the code as it is then, with a compatibility section
  (design §7).

**Approach.**
- First, prove values across commits: reference values per methodology, and a load-time check
  of the catalog.
- Then fix the three defects.
- Every task is test-first, in five steps:
  1. write the failing test;
  2. watch it fail;
  3. write the minimum code;
  4. watch it pass;
  5. commit.

**Tech stack:** Python 3.12, pytest (+ xdist, Hypothesis), DuckDB and Postgres editions,
pyarrow; syrupy (test-only) from S0b.

**Conventions for every task:**
- Commits are authored and committed as `Rossano <rossano.schifanella@gmail.com>`, with no
  trailers.
- One PR per stage (S0 is two PRs: S0a and S0b). The branch is pushed; the PR is opened by
  the owner.
- Run tests with the project environment (`make install-dev` once). Commands below use
  `.venv/bin/python -m pytest`, with `PYTHONPATH=src:.` where a script needs it.
- No value of `legacy_v0` or `legacy_v4_16` may move, in any stage, with one exception:
  legacy region sums move once, in S9, by a signed-off last-bit change.

**Decisions taken** (design §10):
1. **Legacy region sums** are ordered by `source_record_ref`, not `child_id`, in S9 with the
   reduction rule: a signed-off one-time last-bit move. Until then, the reference values compare
   region figures within 32 ulps (the measured spread between fresh projects is about 15); from
   S9 on, exactly.
2. **Structure nodes kept across runs:** decided on S6's measurements. Candidates are the
   nearest-destination fields and the density pass.
3. **Postgres default executor workers** stay at 1 until the CPU budget lands (S6) and is
   measured.
4. **Phases:** both workflow phases are kept; the graph decides demand and order, and phase
   freshness is a projection of the plan (ADR 0021, written in S4).
5. **Provenance:** a reproducibility package (RO-Crate) per published generation (S11), not
   per-task lineage events.
6. **Coverage:** small bundled fixtures (S0b), and a coverage test over every registered
   indicator.

---

## S0a: reference values and a validated registry (PR 1)

### Task 1: Move the reference-run helpers into the test kit

**Files:**
- Create: `tests/_support/reference_project.py`
- Modify: `tests/e2e/test_reference_project_layout_parity.py` (remove `_client`, `_run`,
  `_results`; import them)

**Step 1: Create the module.** Move the three helpers verbatim, renamed `reference_client`,
`run_reference` and `read_reference_values`, with the same bodies and docstrings. Move their
imports with them: `DeploymentConfig`, `TestClient`, `seed_draft`, `start_workflow`,
`wait_for_workflow`, `json`, `struct`. Add:

```python
"""The bundled Las Palmas reference project, run end to end through the API.

Shared by the routing-layout parity test and the committed reference values
(tests/e2e/test_reference_values.py): one way to run it, one way to read what
it stored."""

ReferenceValues = dict[tuple[str, str, str, str], tuple[Any, ...]]
"""(indicator, network mode, feature type, source_record_ref) -> (computed_at,
value_type, value bits, value_text, value_json, unit, quality_flag,
confidence, lineage_json)."""
```

**Step 2: Point the parity test at it.**

```python
from tests._support.reference_project import (
    read_reference_values,
    run_reference,
)
```

Replace `_run(` with `run_reference(` and `_results(` with `read_reference_values(`.

**Step 3: Verify that collection is unchanged and the default parametrisation passes.**

```
.venv/bin/python -m pytest --collect-only -q tests/e2e/test_reference_project_layout_parity.py
.venv/bin/python -m pytest -q -p no:benchmark tests/e2e/test_reference_project_layout_parity.py -k legacy_v4_16
```

Expected: 3 tests collected; `1 passed` (about 2.5 minutes).

**Step 4: Commit.** `test: the reference project's run and read helpers move to the test kit`

### Task 2: Summarise a run's values per indicator

**Files:**
- Create: `tests/_support/reference_values.py`
- Test: `tests/unit/test_reference_values_digest.py`

**Step 1: Write the failing tests.**

```python
"""Tier 2: the per-indicator summary the committed reference values are made of."""

import struct

import pytest

from tests._support.reference_values import SMALL_SLUG_ROWS, summarize

pytestmark = pytest.mark.unit


def _row(value: float | None, *, at: str = "t0", lineage: str = "{}") -> tuple:
    bits = None if value is None else struct.pack("!d", value)
    return (at, "numeric", bits, None, None, "%", "ok", None, lineage)


def _values(n: int, *, slug: str = "big", first: float = 0.5) -> dict:
    return {
        (slug, "walk", "grid_cell", f"c{i:05d}"): _row(first if i == 0 else float(i))
        for i in range(n)
    }


def test_the_summary_does_not_depend_on_row_order() -> None:
    values = _values(SMALL_SLUG_ROWS + 5)
    reversed_values = dict(reversed(list(values.items())))
    assert summarize(values) == summarize(reversed_values)


def test_one_bit_changes_the_digest() -> None:
    a = summarize(_values(SMALL_SLUG_ROWS + 5, first=0.5))
    b = summarize(_values(SMALL_SLUG_ROWS + 5, first=0.5000000000000001))
    assert a["big|walk"]["sha256"] != b["big|walk"]["sha256"]


def test_computed_at_and_lineage_are_not_values() -> None:
    a = {("s", "walk", "region", "r"): _row(1.0, at="t0", lineage='{"code":"a"}')}
    b = {("s", "walk", "region", "r"): _row(1.0, at="t9", lineage='{"code":"b"}')}
    assert summarize(a) == summarize(b)


def test_a_small_slug_keeps_its_values_exactly() -> None:
    summary = summarize({("pop_x", "walk", "region", "r1"): _row(0.1)})
    assert summary["pop_x|walk"]["values"] == [
        ["region", "r1", (0.1).hex(), None, None, "%", "ok", None]
    ]
    assert "sha256" not in summary["pop_x|walk"]


def test_a_large_slug_keeps_a_digest_count_and_samples() -> None:
    entry = summarize(_values(SMALL_SLUG_ROWS + 5))["big|walk"]
    assert entry["rows"] == SMALL_SLUG_ROWS + 5
    assert len(entry["sha256"]) == 64
    assert len(entry["samples"]) == 3
```

**Step 2: Run the tests and see them fail.**
`.venv/bin/python -m pytest -q tests/unit/test_reference_values_digest.py` fails with
`ModuleNotFoundError`.

**Step 3: Implement.**

```python
"""Per-indicator summaries of a reference run, compared across commits.

A slug with few rows (a region figure) keeps its values exactly, as float hex,
so a difference can be shown and, where allowed, measured in ulps. A slug with
many rows keeps a SHA-256 over its sorted rows, the row count and three sample
rows. Rows are keyed by source_record_ref, never by feature id: feature ids are
per project. ``computed_at`` and ``lineage_json`` are not values and are left
out."""

from __future__ import annotations

import hashlib
import json
import struct
from typing import Any

SMALL_SLUG_ROWS = 16


def _cell(value: Any) -> Any:
    if isinstance(value, bytes):  # value bits, packed big-endian as "!d"
        return struct.unpack("!d", value)[0].hex()
    return value


def _rows_by_slug(values: dict[tuple[str, ...], tuple[Any, ...]]) -> dict[str, list[list[Any]]]:
    out: dict[str, list[list[Any]]] = {}
    for (slug, mode, ftype, ref), (_at, _vtype, bits, text, js, unit, flag, conf, _lin) in values.items():
        out.setdefault(f"{slug}|{mode}", []).append(
            [ftype, ref, _cell(bits), text, js, unit, flag, conf]
        )
    for rows in out.values():
        rows.sort(key=lambda r: (r[0], r[1]))
    return out


def summarize(values: dict[tuple[str, ...], tuple[Any, ...]]) -> dict[str, dict[str, Any]]:
    summary: dict[str, dict[str, Any]] = {}
    for key, rows in sorted(_rows_by_slug(values).items()):
        if len(rows) <= SMALL_SLUG_ROWS:
            summary[key] = {"values": rows}
            continue
        digest = hashlib.sha256()
        for row in rows:
            digest.update(json.dumps(row, separators=(",", ":")).encode())
            digest.update(b"\n")
        step = max(1, len(rows) // 3)
        summary[key] = {
            "rows": len(rows),
            "sha256": digest.hexdigest(),
            "samples": [rows[0], rows[step], rows[-1]],
        }
    return summary
```

**Step 4: Run the tests and see them pass.** Same command: `5 passed`.

**Step 5: Commit.** `test: summarise a reference run per indicator, keyed by record`

### Task 3: Compare two summaries, with ulps for small slugs

**Files:**
- Modify: `tests/_support/reference_values.py`
- Test: `tests/unit/test_reference_values_digest.py`

**Step 1: Write the failing tests** (append):

```python
import math

from tests._support.reference_values import compare


def _region(value: float) -> dict:
    return summarize({("pop_x", "walk", "region", "r1"): _row(value)})


def test_identical_summaries_have_no_differences() -> None:
    assert compare(_region(0.1), _region(0.1), ulps=0) == []


def test_a_region_value_within_the_allowed_ulps_is_equal() -> None:
    assert compare(_region(0.1), _region(math.nextafter(0.1, 1.0)), ulps=4) == []
    assert compare(_region(0.1), _region(math.nextafter(0.1, 1.0)), ulps=0) != []


def test_a_digest_difference_names_the_slug() -> None:
    a = summarize(_values(SMALL_SLUG_ROWS + 5, first=0.5))
    b = summarize(_values(SMALL_SLUG_ROWS + 5, first=0.25))
    (difference,) = compare(a, b, ulps=4)
    assert difference.startswith("big|walk:")


def test_missing_and_new_slugs_are_reported() -> None:
    differences = compare(_region(0.1), summarize(_values(SMALL_SLUG_ROWS + 1)), ulps=0)
    assert any(d.startswith("pop_x|walk: missing") for d in differences)
    assert any(d.startswith("big|walk: new") for d in differences)
```

**Step 2: Run them and see them fail** (`ImportError: compare`).

**Step 3: Implement** (append to the module):

```python
import math


def _ulps(a: float, b: float) -> float:
    if a == b:
        return 0
    return abs(a - b) / math.ulp(max(abs(a), abs(b)))


def _same_row(a: list[Any], b: list[Any], ulps: int) -> bool:
    if a[:2] != b[:2] or a[3:] != b[3:]:
        return False
    if a[2] is None or b[2] is None:
        return a[2] == b[2]
    return _ulps(float.fromhex(a[2]), float.fromhex(b[2])) <= ulps


def compare(
    expected: dict[str, dict[str, Any]], actual: dict[str, dict[str, Any]], *, ulps: int
) -> list[str]:
    """Human-readable differences, one per slug; empty when equal. ``ulps``
    applies only to small slugs' numeric values."""
    out: list[str] = []
    for key in sorted(set(expected) | set(actual)):
        if key not in actual:
            out.append(f"{key}: missing")
        elif key not in expected:
            out.append(f"{key}: new")
        elif "values" in expected[key] and "values" in actual[key]:
            e, a = expected[key]["values"], actual[key]["values"]
            if len(e) != len(a) or not all(_same_row(x, y, ulps) for x, y in zip(e, a)):
                out.append(f"{key}: {e} -> {a}")
        elif expected[key] != actual[key]:
            e, a = expected[key], actual[key]
            out.append(
                f"{key}: rows {e.get('rows')} -> {a.get('rows')}, "
                f"samples {e.get('samples')} -> {a.get('samples')}"
            )
    return out
```

**Step 4: Run them and see them pass** (`9 passed`).

**Step 5: Commit.** `test: compare reference summaries, with ulps for region figures`

### Task 4: The reference-values test, and its regeneration

**Files:**
- Create: `tests/e2e/test_reference_values.py`
- Create: `tests/fixtures/reference_values/` (filled in Task 5)
- Modify: `Makefile` (target `reference-values`)

**Step 1: Write the test.**

```python
"""Tier 5: every value of the reference project, against committed values.

The layout-parity test compares two runs of one commit; this compares a run
with the values committed in tests/fixtures/reference_values/, so a change
that moves a number fails here unless its regenerated values are committed
and reviewed. Regenerate with ``make reference-values``.

Region figures are compared within ULPS until their sums are ordered by
record (design S9); every other value must keep its exact bits. The runs use
the production configuration: sample points are not persisted, as in a
deployment (a nightly test checks that persisting them changes nothing)."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings.examples import las_palmas_2025_reference_template
from tests._support.reference_project import read_reference_values, run_reference
from tests._support.reference_values import compare, summarize

pytestmark = [pytest.mark.e2e, pytest.mark.pipeline, pytest.mark.timeout(1800)]

FIXTURES = Path(__file__).parents[1] / "fixtures" / "reference_values"
ULPS = 32  # the measured spread is about 15; exact from S9 on
UPDATE = os.environ.get("GHSCI_UPDATE_REFERENCE_VALUES") == "1"


@pytest.fixture(autouse=True)
def _no_image_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ghsci.imagery.sentinel2.search", lambda *_: [])


# Every methodology on every value-path PR (design §5), not only the default.
@pytest.mark.parametrize("methodology", ["legacy_v0", "legacy_v4_16", "v1"])
def test_the_reference_values_have_not_moved(tmp_path: Path, methodology: str) -> None:
    config = las_palmas_2025_reference_template(codename="lp-reference-values")
    body = config.model_copy(update={"methodology": methodology}).model_dump(
        mode="json", by_alias=True
    )
    data = tmp_path / "data"
    run_reference(data, str(uuid4()), body)
    values, _ = read_reference_values(data)
    actual = summarize(values)

    path = FIXTURES / f"{methodology}.json"
    if UPDATE:
        # What moved, exactly, for the PR description (Task 5, step 4).
        moved = compare(json.loads(path.read_text()), actual, ulps=0) if path.exists() else []
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(actual, indent=1, sort_keys=True) + "\n")
        with (FIXTURES / "CHANGES.txt").open("a") as changes:
            changes.writelines(f"{methodology} {line}\n" for line in moved)
        pytest.skip(f"wrote {path}; {len(moved)} indicator(s) moved")
    expected = json.loads(path.read_text())
    differences = compare(expected, actual, ulps=ULPS)
    assert not differences, (
        f"{len(differences)} indicator(s) moved under {methodology}:\n"
        + "\n".join(differences[:20])
    )
```

**Step 2: Add the Makefile target** (near `test-e2e`):

```make
# Regenerate the committed reference values (tests/fixtures/reference_values/),
# all three methodologies, about 8 minutes. Review the diff per indicator.
reference-values:
	rm -f tests/fixtures/reference_values/CHANGES.txt
	GHSCI_UPDATE_REFERENCE_VALUES=1 $(PY) -m pytest -q -p no:benchmark \
	  tests/e2e/test_reference_values.py $(PYTEST_ARGS)
	@cat tests/fixtures/reference_values/CHANGES.txt 2>/dev/null || true
```

**Step 3: Run without fixtures and see it fail.**
`.venv/bin/python -m pytest -q tests/e2e/test_reference_values.py -k legacy_v4_16` fails
with `FileNotFoundError: …/legacy_v4_16.json`.

**Step 4: Commit.** `test: the reference project's values, compared across commits`

### Task 5: Generate, check and commit the reference values

**Step 1: Generate.** Run `make reference-values`. Expected: `3 skipped (wrote …)`, and three
files under `tests/fixtures/reference_values/`.

**Step 2: Check that a fresh project reproduces them.**

```
.venv/bin/python -m pytest -q -p no:benchmark tests/e2e/test_reference_values.py
```

Expected: `3 passed`. This is a second fresh project, so region figures may differ by
≤ 32 ulps, and that is allowed. Record the largest difference seen per methodology in the
commit message: it is the evidence for the tolerance.

**Step 3: Check that the fixtures catch a change.** Patch one kernel locally, for example
multiply `score_array`'s result by `1.0000001`, and run again. It should fail and name the
access slugs. Revert the patch.

**Step 4: Make a regeneration reviewable.** The repository has no protected branches
(ADR 0013), so a CODEOWNERS rule would not be enforced. Instead, a regeneration records what
moved: the test appends `compare()`'s lines (exact, 0 ulps) to
`tests/fixtures/reference_values/CHANGES.txt`, and `make reference-values` prints it. Add
`CHANGES.txt` to `.gitignore`. A PR that regenerates values pastes that list into its
description, one line per moved indicator.

**Step 5: Commit.** `test: committed reference values for legacy_v0, legacy_v4_16 and v1`

### Task 5b: Every indicator has reference values, or a reason why not

**Files:**
- Create: `tests/unit/test_reference_values_coverage.py`
- Create: `tests/fixtures/reference_values/EXCLUDED.toml`

**Step 1: Write the test.**

```python
"""Tier 2: every registered indicator is covered by the committed reference
values, or is listed in EXCLUDED.toml with the reason it cannot be."""

import json
import tomllib
from pathlib import Path

import pytest

from ghsci.indicators.registry import indicator_registry

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[1] / "fixtures" / "reference_values"


def _covered() -> set[str]:
    slugs: set[str] = set()
    for path in FIXTURES.glob("*.json"):
        slugs |= {key.split("|", 1)[0] for key in json.loads(path.read_text())}
    return slugs


def test_every_indicator_has_reference_values_or_a_reason() -> None:
    excluded = tomllib.loads((FIXTURES / "EXCLUDED.toml").read_text())
    assert all(reason.strip() for reason in excluded.values()), "an exclusion needs a reason"
    registered = {spec.slug for spec in indicator_registry.all_specs()}
    missing = registered - _covered() - set(excluded)
    assert not missing, f"no reference values and no exclusion: {sorted(missing)}"
    stale = set(excluded) & _covered()
    assert not stale, f"excluded but covered, remove from EXCLUDED.toml: {sorted(stale)}"
```

Summary keys are `slug|mode` (Task 2), so the slug is the part before the first `|`.

**Step 2: Fill `EXCLUDED.toml`.** Run the test, and give every missing slug a reason, by
family: custom-area indicators (the reference project has no custom-area layer), urban heat
and green cover (no imagery: the catalogue is stubbed), and any other family the run shows.
One `slug = "reason"` line each, sorted. S0b's bundled fixtures empty this list.

**Step 3: Run it and see it pass; commit.**
`test: every indicator has reference values, or a recorded reason why not`

### Task 6: `IndicatorRegistry.validate()`

**Files:**
- Modify: `src/ghsci/indicators/registry.py`
- Modify: `src/ghsci/indicators/__init__.py` (call it at load)
- Test: `tests/unit/test_registry_validate.py`

**Step 1: Write the failing tests.**

```python
"""Tier 2: the catalog is checked as a whole when it loads."""

import pytest

from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.registry import (
    IndicatorRegistry,
    IndicatorRegistryValidationError,
    indicator_registry,
)

pytestmark = pytest.mark.unit


def _composite(
    registry: IndicatorRegistry, slug: str, depends_on: str, grain: str = "region"
) -> None:
    @indicator(
        slug=slug, name=slug, description="d", result_grain=grain,
        value_type="numeric", computation_kind="composite",
        inputs={"x": IndicatorResultInput(dependency_indicator_slug=depends_on)},
    )
    def kernel(ctx, inputs):  # pragma: no cover - never run
        raise NotImplementedError

    # The decorator registers in the process-wide registry; move the kernel
    # to the local one so the real catalog is untouched.
    indicator_registry.unregister(kernel)
    registry.register(kernel)


def test_the_builtin_catalog_is_valid() -> None:
    indicator_registry.validate()


def test_a_misspelled_dependency_fails_at_load() -> None:
    registry = IndicatorRegistry()
    _composite(registry, "region_thing", depends_on="grid_thnig")
    with pytest.raises(IndicatorRegistryValidationError, match="region_thing.*grid_thnig"):
        registry.validate()


def test_a_self_dependency_fails_at_load() -> None:
    registry = IndicatorRegistry()
    _composite(registry, "loop", depends_on="loop")
    with pytest.raises(IndicatorRegistryValidationError, match="depends on itself"):
        registry.validate()


def test_an_unknown_grain_fails_at_load() -> None:
    registry = IndicatorRegistry()
    _composite(registry, "base", depends_on="base", grain="regoin")
    with pytest.raises(IndicatorRegistryValidationError, match="unknown grain"):
        registry.validate()
```

`@indicator` always registers in the process-wide registry (`decorator.py:398-401`), hence
the unregister and re-register. If the decorator itself rejects an unknown grain, drop that
test: the spec already enforces it.

**Step 2: Run them and see them fail** (`ImportError: IndicatorRegistryValidationError`).

**Step 3: Implement.**

```python
GRAINS = frozenset({"sample_point", "grid_cell", "region", "custom_area"})


class IndicatorRegistryValidationError(ValueError):
    """The registered catalog is inconsistent; raised at load, naming every problem."""


def validate(self) -> None:
    """Whole-catalog rules that no single spec can check:
    - every dependency, ``output_of`` target and result grain exists;
    - no indicator depends on itself;
    - no input kind the engine cannot resolve (AssetInput, ParameterInput)."""
    problems: list[str] = []
    slugs = set(self._kernels)
    for spec in self.all_specs():
        if spec.result_grain not in GRAINS:
            problems.append(f"{spec.slug}: unknown grain {spec.result_grain!r}")
        if spec.output_of is not None and spec.output_of not in slugs:
            problems.append(f"{spec.slug}: output_of {spec.output_of!r} is not registered")
        for alias, inp in spec.inputs.items():
            kind = getattr(inp, "input_kind", None)
            if kind in ("asset", "parameter"):
                problems.append(f"{spec.slug}.{alias}: input kind {kind!r} is not resolvable")
            target = getattr(inp, "dependency_indicator_slug", None)
            if target is None:
                continue
            if target == spec.slug:
                problems.append(f"{spec.slug}.{alias}: depends on itself")
            elif target not in slugs:
                problems.append(f"{spec.slug}.{alias}: depends on {target!r}, not registered")
    if problems:
        raise IndicatorRegistryValidationError("; ".join(sorted(problems)))
```

Confirm the `input_kind` literals of `AssetInput` and `ParameterInput` in
`idl.py:283-300`. In `indicators/__init__.py`, after `_metric_publications()`, add
`indicator_registry.validate()`.

**Step 4: Run the new tests and the unit tier.**

```
.venv/bin/python -m pytest -q tests/unit/test_registry_validate.py
make test-unit
```

Expected: all pass. A failure in `test_the_builtin_catalog_is_valid` is a real catalog bug:
report it, don't relax the rule.

**Step 5: Commit.** `feat(indicators): the catalog is validated as a whole when it loads`

### Task 7: `build_builtin_registry()`

**Files:**
- Modify: `src/ghsci/indicators/registry.py`
- Test: `tests/unit/test_registry_validate.py`

**Step 1: Write the failing test.**

```python
from ghsci.indicators.registry import build_builtin_registry


def test_a_built_registry_is_the_builtin_catalog_and_independent() -> None:
    built = build_builtin_registry()
    assert {s.slug for s in built.all_specs()} == {s.slug for s in indicator_registry.all_specs()}
    some = next(iter(built.all_specs())).slug
    built.unregister(some)
    assert some in indicator_registry
```

**Step 2: Implement.**

```python
def build_builtin_registry() -> IndicatorRegistry:
    """A fresh registry holding every builtin indicator: tests and tools use it
    instead of mutating the process-wide one."""
    import ghsci.indicators.builtins  # noqa: F401  (registers on first import)

    registry = IndicatorRegistry()
    for spec in indicator_registry.all_specs():
        registry.register(indicator_registry.get(spec.slug))
    registry.validate()
    return registry
```

**Step 3: Run it, run `make test-unit`, then commit.**
`feat(indicators): build a fresh builtin registry instead of mutating the global one`

**S0a done when:** `make test-fast` passes; `tests/e2e/test_reference_values.py` passes for
all three methodologies; the coverage test passes with every exclusion explained; the branch is
pushed and the PR is opened by the owner.

---

## S0b: coverage and gates (PR 2)

This stage is planned in detail when S0a has merged. Its tasks and the outcome of each:

1. **Bundled fixtures.** Small, committed inputs that let the reference run reach the families
   S0a excluded:
   - Sentinel-2 tiles clipped to the reference area, served to the imagery loader by a stubbed
     catalogue (green cover, NDVI);
   - a custom-area layer of a few polygons;
   - a heat-enabled variant of the reference configuration.

   Outcome: `EXCLUDED.toml` is empty, or each remaining line names the stage that removes it.
   The fixtures stay under a size budget stated in the PR.
2. **A stable export interface for reference values.** A storage-interface method on both
   editions, `indicator_result.iter_current_values()`, yields (indicator, mode, feature type,
   record ref, value, flag, unit, confidence, lineage) for the current scenario-free results.
   `read_reference_values` uses it instead of SQL on `curated.*` tables, so S8's storage change
   cannot break the oracle. (The HTTP export, `indicator_results.py:416`, is per result set and
   carries neither record refs nor flags.) Outcome: the same summaries, byte for byte, through
   the method as through the tables, on both editions.
3. **The same-database soundness gate,** `scripts/identity_soundness.py --base <rev>`:
   1. run the reference project at the base commit, in a temporary worktree;
   2. upgrade to the head on the *same* data directory, and run, letting the plan reuse;
   3. force a recompute of every slug;
   4. fail every slug that was reused in step 2 but whose recompute in step 3 differs.

   - Lock-file PRs run base and head in their own environments (`uv sync` per worktree).
   - "Value-path PR" is decided by path rules in `scripts/ci_changes.py`, independent of the
     closure under test.
   - **Report-only until S3**, which makes it a CI gate on value-path PRs (design §5).

   Outcome: on a no-op change it reports nothing; on a planted stale reuse (a kernel edited
   while its key is pinned) it fails and names the slug.
4. **One shared reference run per methodology.** A CI job runs the reference project once per
   methodology and uploads the data directory; the reference-values test, the layout parity
   test and the soundness gate read it instead of each running the project. Outcome: CI
   minutes for value-path PRs reported before and after.
5. **Postgres nightly reference.** The reference-values test on the Postgres edition, nightly.
   Outcome: same summaries as DuckDB within the tolerance, or a recorded edition difference.
6. **Persisted intermediates equal production.** A nightly run with
   `GHSCI_PERSIST_SAMPLE_GRAIN=1` compares every non-sample value with the production-mode
   reference.
7. **Costs.** Hours to recompute every indicator, per project size: Las Palmas, Turin, and a
   London-scale project; and the cost of the partition digest (design §4.2) on the largest
   products at London scale. Written to `docs/` so every later stage states its cost.
8. **syrupy in the test extra.** `pyproject.toml` gets `syrupy` in `test`, and `uv.lock` is
   regenerated with the locked `uv` (only syrupy may appear in the diff).
9. **Catalog roster snapshot.** `tests/unit/test_catalog_roster.py` records, per slug: grain,
   computation kind, storage, execution class, resolution strategy per input, dependencies,
   published family. It is one syrupy snapshot per family module.
   - It replaces the pinned counts in:
     - `test_indicator_decorators_m10_4d.py:114`;
     - `test_indicator_decorators_m10_4c.py:148`;
     - `test_indicator_covariates.py:203`;
     - `test_custom_area_specs.py:21,32`;
     - `test_catalog_execution_contract.py:192-290` (the strategy totals);
     - `test_indicator_performance_certification.py:62-75`.

     Each replaced assertion is checked to be implied by the roster before it is deleted.
10. **Catalog-wide invariants** on `ghsci.testing.synthetic` data, parametrised over every
    slug:
    - run twice, same bits;
    - one worker equals four workers;
    - every value is inside the spec's range and type.
11. **Deterministic budgets** per execution class, from the counters that exist:
    `db_statement_count`, rows materialised, `input_strategy_*`. They are asserted on the
    synthetic project.
12. **Test kit consolidation.** The most-imported private helpers move to `tests/_support/`:
    `_seed_minimal_project`, the `DeploymentConfig` builders and the graph builders. Tests use
    `build_builtin_registry()` instead of mutating `indicator_registry`, file by file.

**S0b done when:**
- no indicator lacks reference values without a stage that removes its exclusion;
- no test pins a catalog count;
- the invariants and budgets run in `make test-unit` within one minute;
- the soundness gate reports nothing on a no-op change and catches the planted stale reuse;
- recompute hours are written down for the three project sizes.

---

## S1: defects (PR 3)

### Task 1: Completion is guarded on `running`

**Files:**
- Modify: `src/ghsci/storage/errors.py` (new `ResultSetNotRunningError`)
- Modify: `src/ghsci/storage/duckdb/indicator_result.py` (`complete_result_set`)
- Modify: `src/ghsci_server/storage_postgres/indicator_result.py` (`_complete_on`)
- Modify: `src/ghsci/storage/interfaces/indicator_result.py` (docstring: "raises
  ResultSetNotRunningError when the set is no longer running")
- Test: `tests/contract/test_indicator_report_serving_contract.py` (runs on both editions)

**Step 1: Write the failing test.**

```python
from ghsci.storage.errors import ResultSetNotRunningError


@pytest.mark.contract
def test_a_finished_result_set_cannot_be_completed_again(project_backend: Any) -> None:
    _seed_indicator(project_backend)
    repo = project_backend.indicator_result
    done = _open_set(project_backend, mode="walk")
    repo.complete_result_set(done.id, status="succeeded", completed_at=datetime.now(UTC))

    with pytest.raises(ResultSetNotRunningError):
        repo.complete_result_set(done.id, status="failed", completed_at=datetime.now(UTC))
    assert repo.get_result_set(done.id).status == "succeeded"
```

**Step 2: Run it and see it fail on both editions.**

```
.venv/bin/python -m pytest -q tests/contract/test_indicator_report_serving_contract.py -k "cannot_be_completed"
```

Expected: two failures (DID NOT RAISE). The Postgres edition needs
`GHSCI_TEST_POSTGRES_DSN`, as in CI.

**Step 3: Implement.**
- **`errors.py`:**
  `class ResultSetNotRunningError(StorageError): """A result set left 'running' already; a completion must not overwrite its outcome."""`
- **DuckDB:** add `AND status = 'running'` to both `UPDATE`s, and replace the existence
  pre-check with a status check:

  ```python
  row = self._con.execute(
      "SELECT status FROM curated.indicator_result_set WHERE id = ?",
      [str(result_set_id)],
  ).fetchone()
  if row is None:
      raise NotFoundError(str(result_set_id))
  if row[0] != "running":
      raise ResultSetNotRunningError(f"{result_set_id} is {row[0]}")
  ```

- **Postgres:** add `AND status = 'running'` to the `WHERE`. When `RETURNING` gives no row,
  read the status to choose between `NotFoundError` and `ResultSetNotRunningError`.

**Step 4: Run the test, the contract tier and the worker tests.**

```
make test-contract
.venv/bin/python -m pytest -q tests/unit -k "worker or result_set" tests/integration -k "worker"
```

The worker's best-effort failure marking (`worker.py:515-563`) already catches and logs
errors. A test that now sees `ResultSetNotRunningError` there is the defect this task fixes;
update its expectation and say so in the commit.

**Step 5: Commit.** `fix(storage): a finished result set cannot be completed again`

### Task 2: The orphan reconcile keeps a result's lineage

**Files:**
- Modify: `reconcile_orphaned` in both editions
- Test: `tests/contract/test_indicator_report_serving_contract.py`

**Step 1: Extend the existing test.** In
`test_reconcile_orphaned_indicator_result_sets`, open `stale` with
`lineage_json={"methodology": {"name": "legacy_v4_16"}}`, then assert after the reconcile:

```python
assert reconciled.lineage_json["reason"] == "orphaned"
assert reconciled.lineage_json["methodology"] == {"name": "legacy_v4_16"}
```

**Step 2: Run it and see it fail** (`KeyError: 'methodology'`) on both editions.

**Step 3: Implement.**
- **DuckDB:** `lineage_json = json_merge_patch(COALESCE(lineage_json, '{}'), '{"reason":"orphaned"}')`
- **Postgres:** `lineage_json = COALESCE(lineage_json, '{}'::jsonb) || '{"reason":"orphaned"}'::jsonb`

**Step 4: Run the contract tier, then commit.**
`fix(storage): reconciling an orphaned result set keeps its lineage`

### Task 3: Indicator threads carry the run's log context and their task id

Only the log context crosses into the pool thread. Copying the whole context
(`contextvars.copy_context()`) would also carry the Postgres connection and the unit of work,
which ADR 0018 forbids sharing across threads (`storage_postgres/_connection.py:250` holds the
connection in a context variable).

**Files:**
- Modify: `src/ghsci/observability.py` (new `run_with_log_context`)
- Modify: `src/ghsci/orchestration/orchestrator.py:1353` (submit through it)
- Test: `tests/unit/test_observability.py`

**Step 1: Write the failing test.**

```python
import contextvars
from concurrent.futures import ThreadPoolExecutor

from ghsci.observability import current_log_context, log_context, run_with_log_context

# Stands in for the Postgres connection the storage layer keeps in a context variable.
_connection: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "test_connection", default=None
)


def test_a_pooled_task_gets_the_callers_log_context_and_nothing_else() -> None:
    def seen() -> tuple[dict[str, str], str | None]:
        return current_log_context(), _connection.get()

    token = _connection.set("the caller's connection")
    try:
        with log_context(run_id="r1", project_id="p1"), ThreadPoolExecutor(1) as pool:
            captured = current_log_context()
            log, connection = pool.submit(
                run_with_log_context, captured, seen, task_id="t7"
            ).result()
    finally:
        _connection.reset(token)
    assert log == {"run_id": "r1", "project_id": "p1", "task_id": "t7"}
    assert connection is None


def test_a_pooled_task_leaves_no_context_behind() -> None:
    with ThreadPoolExecutor(1) as pool:
        pool.submit(run_with_log_context, {"run_id": "r1"}, lambda: None, task_id="t7").result()
        assert pool.submit(current_log_context).result() == {}
```

**Step 2: Run it and see it fail** (`ImportError: run_with_log_context`).

**Step 3: Implement.** `current_log_context()` already returns a copy, so it is the capture;
the new function rebinds that copy, plus the task's own fields, in the pool thread:

```python
def run_with_log_context[T](
    captured: Mapping[str, str], fn: Callable[..., T], *args: Any, **fields: Any
) -> T:
    """Run ``fn(*args)`` with the log context ``captured`` in the submitting
    thread (``current_log_context()``), plus ``fields``.

    For thread pools, whose threads do not inherit the submitting thread's
    context variables. Only the log context crosses: the storage layer's
    connection and unit of work must not (ADR 0018)."""
    with log_context(**captured, **fields):
        return fn(*args)
```

Import `Callable` and `Mapping` from `collections.abc`. A field in both `captured` and
`fields` is a `TypeError`; the orchestrator never passes one twice, and that is the right
failure if it did.

In the orchestrator, import `current_log_context` and `run_with_log_context` from
`ghsci.observability`, and capture once per dispatch in the submitting thread:

```python
captured = current_log_context()
in_flight[
    pool.submit(
        run_with_log_context,
        captured,
        _run_measured,
        slug,
        tid,
        unavailable,
        upstream,
        performance,
        task_id=str(tid),
    )
] = slug
```

`_run_measured` takes five positional arguments (`orchestrator.py:1166`), so no wrapper is
needed.

**Step 4: Run the test, the orchestrator integration tests, and one log check.**

```
.venv/bin/python -m pytest -q tests/unit/test_observability.py tests/integration/test_orchestrator.py
```

Then run one workflow on the synthetic project with JSON logs, and check that every
`ghsci.indicators` line carries `run_id`, `project_id` and `task_id`.

**Step 5: Add a CHANGELOG line, then commit.**
- CHANGELOG: `Logs: every indicator log line now carries its run, project and task ids, so one run's indicators can be followed in the server log.`
- Commit: `fix(observability): indicator threads carry the run's log context and their task id`

**S1 done when:** `make test-fast test-integration` passes on both editions, and the
reference values are unchanged.

---

## S2–S14: criteria now, detailed plans later

Every stage below also meets design §7: the soundness gate passes (from S3), Las Palmas and
Turin are measured before and after, and its detailed plan has a compatibility section
(read-compatibility for one release, an N against N−1 test on the same database, the
recompute in hours with the pre-warm command, and the flag where there is one). "Reference
values unchanged" means every methodology, within 32 ulps for region figures until S9, exact
after.

| Stage | Starts when | Done when (measured) | Compatibility |
|---|---|---|---|
| **S2** Scenarios out of the engine | S1 merged | No scenario parameter or branch remains in `indicators/`, `orchestration/`, or the result stores' write paths. Layer routes refuse `scenario_id` with a 422 that says scenarios are not computed. The scenario library code and data model stay, with their tests. Reference values unchanged. Engine lines reported. | Result sets with a scenario stay readable. |
| **S3** Identity | S2 merged | One key per node, with every term of design §4.2: the import closure from the node entry minus the exclusion list; transitive libraries and Python; the DuckDB spatial extension, or PostGIS, with GEOS, PROJ and EPSG; `scientific_resources` and bundled data as sources; the declared methodology rules, enforced by a view whose `UndeclaredRuleError` is not an `AttributeError`; and the digests of what the node reads. Data products get partition digests, computed by the store in the write transaction (`poi` by category; ids included). Reads outside the declared inputs become inputs. `_input_fingerprint`'s row fingerprint and the audit fingerprint are deleted. Terms are stored, and every recompute records `recompute_reason`. One schema version. Tested: a log edit in `worker.py` and an `osmium` bump recompute 0 indicators; a new pharmacy recomputes only pharmacy access; an identical loader rerun recomputes nothing. The soundness gate is a CI gate on value-path PRs. A pre-warm command recomputes a project ahead of its users. Reference values unchanged. | Everything recomputes once; one release reads the old key form. Hours stated. |
| **S4** The graph as a projection | S3 merged | `ghsci.graph`: `NodeId` and `reads()` for source, loader, data-product, structure, indicator and output nodes, ordered by `graphlib`. It reproduces today's planner, task DAG and loader edges exactly (tested), before anything reads from it. Sources have ids: GTFS by content, imagery by STAC item. `produces_*` is verified both ways: a loader that writes less fails, and one that writes undeclared products fails. A requested output that cannot be computed is an incident with a reason, not a silent absence. `GET /api/v1/projects/{id}/graph?target=<slug>` returns an indicator's chain with keys, digests, statuses and reasons, tested for `pop_pct_access_500m_pt_any_score` down to its sources. Each run writes a manifest. ADR 0021 amends ADR 0003 (D5, D11) and ADR 0016; phase freshness is a projection of the plan; the import contract is updated. | No values move. |
| **S4b** Graph view | S4's endpoint merged | The indicator page draws its chain (nodes, keys, statuses, reasons), and offers it as a list as well as a drawing. Component tests and a journey. | — |
| **S5** Executor | S4 merged | `run_phase` is the only entry. `Orchestrator` is split into node steps of at most 60 lines, and no engine function exceeds 150. `TaskRecord` is written for every node. Resume re-plans instead of replaying. | A new phase version (ADR 0003 D11); the old one kept while any result references it. |
| **S6** Structures and CPU budget | S5 merged | Order-stable tile aggregates first, tested at 1 and 8 DuckDB threads. The 6 kinds of shared structure are declared nodes with keys and task records, built once per run and released when their last consumer finishes (reference count from the plan); the scheduler prefers consumers of built structures. `executor.cpus` (default: `os.sched_getaffinity` on Linux, `os.cpu_count()` elsewhere) is divided among workers, numba threads and DuckDB threads. Turin and London-scale peak memory and wall time before and after; structure persistence decided on these numbers; Postgres workers revisited. | Persistence behind a flag. |
| **S7** Reading | S6 merged | Every input kind is a module with `reads` and `read`. The repository ports the engine reads through return Arrow tables, geometry as binary WKB; each edition's adapter keeps its SQL. `InputResolver` is deleted. No kernel holds a database handle (import contract). The DuckDB global lock is kept. | — |
| **S8** Writing and storing | S7 merged | `ResultBatch` is the only write path, and the grid tail is vectorized. Intermediates are Parquet in the existing artifact cache (`loaders/_artifact_cache.py`), with published generations as garbage-collection roots, and no thunks left. `ResultStoreCore` holds the shared store logic. Postgres has one write path, `unnest` with Arrow columns bound as arrays; a temporary-table `COPY` is considered only if writes measure as the bottleneck. Las Palmas and Turin measured before and after. | Reuse requires the intermediate to be present; result sets without one recompute once. |
| **S9** Reduction | S8 merged | The `reduction` rule is in place, and rollup arithmetic exists once per rule. Legacy region sums are ordered by `source_record_ref`. `v1` and legacy region reference values are regenerated, the moved slugs are listed in the PR and signed off by the owner, and from then on every region figure compares exactly. Region figures are identical across fresh projects (tested). | The one signed-off last-bit move; a CHANGELOG entry. |
| **S10** Checks | S8 merged | Declared assertions with severities, attached to the node they check (design §4.8): product checks as one aggregate query per product through its port, result checks on the in-memory batch. A node whose check blocks is never reused, and its consumers are marked. | Warn-only for one release, then blocking. |
| **S11** Reproducibility package | S4 and S8 merged | Each published generation can be downloaded as an RO-Crate 1.2 (Workflow Run Crate profiles), built on request from its run manifest: the keys and terms, the methodology, the sources with their ids, and the results. Validated against the profile in a test. | — |
| **S12** Authoring | S9 merged | `FamilyRow`, shared inputs, `pt_any` as a combination, derived rollup metadata, typed methodology access, dead surfaces removed, docs generated from the catalog. A new routed destination is 2 edits plus one regeneration (tested by adding one in a test registry). | — |
| **S13** Demand-driven preparation | S4 and S12 merged | Loaders run on the graph's edges (closed PR #423 revisited), and only those the requested outputs need. Map layers and the report are declared demands. Measured: loaders run and downloads made for a project with indicators disabled, before and after. | Behind a flag, with a dry-run report first; nothing is deleted when an output is toggled off. |
| **S14** Shared prepared products | S13 merged | Products whose key has no project term are kept in a shared tier of the artifact cache: OSM clip and parse per extract and area, NDVI and heat composites, GTFS stats. Measured: a second project over the same area prepares none of them again. Cache budget and eviction are reported. | Behind a flag. |

Each stage's detailed plan is written when it starts, from the code as it is then, in the
same task format as above.
