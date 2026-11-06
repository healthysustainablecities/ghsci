# Indicator engine rationalization: implementation plan (2026-11-06)

**Design:** `docs/INDICATOR_PIPELINE_REDESIGN_2026-11-06.md`, version 5: version 3 (approved
2026-11-06) plus a simplicity pass and a third review round, which change mechanisms, not
decisions (design §11.2, §11.3).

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
  4. watch it pass, with `make lint type-check` clean;
  5. commit.

**Tech stack:** Python 3.12, pytest (+ xdist, Hypothesis), DuckDB 2.0 and Postgres editions,
pyarrow; syrupy (test-only) from S0b.

**Conventions for every task:**
- Commits are authored and committed as `Rossano <rossano.schifanella@gmail.com>`, with no
  trailers.
- One PR per stage (S0 is two PRs: S0a and S0b). The branch is pushed; the PR is opened by
  the owner.
- Run tests with the locked project environment (`make install-dev` once): Python 3.12,
  `duckdb==2.0.0`, the spatial extension, pytest-timeout. Commands below use
  `.venv/bin/python -m pytest -p no:benchmark`, with `PYTHONPATH=src:.` where a script needs
  it. The contract tier's Postgres edition needs `GHSCI_TEST_POSTGRES_DSN`, as in CI.
- Imports go at the top of each file, merged with the ones already there; the code blocks
  below show only what a task adds. They are not formatter-exact: run `ruff format` on the
  files a task touches before `make lint`.
- No value of `legacy_v0` or `legacy_v4_16` may move, in any stage, with one exception:
  legacy reductions move once, in S9, by a signed-off last-bit change.
- **Release trains** (design §7): PRs merge one by one, and production is promoted in trains.
  Every file in `src/ghsci/indicators/` is hashed into today's keys, so S0a, S1 and S2 each
  recompute every project under today's identity. They ship to production together with S3
  (train 1), behind one pre-warm. Each of those PRs adds a CHANGELOG line saying so.

**Decisions taken** (design §10):
1. **Legacy region sums** are ordered by `source_record_ref` (with the feature id as a
   tie-break), not `child_id`, in S9 with the reduction rule: a signed-off one-time last-bit
   move. Until then, the reference values compare region figures within 32 ulps (the
   measured spread between fresh projects is about 15); from S9 on, exactly.
2. **Structure nodes kept across runs:** decided on S6's measurements. Candidates are the
   nearest-destination fields and the density pass.
3. **Postgres default executor workers** stay at 1 until the CPU budget lands (S6) and is
   measured.
4. **Phases:** the three workflow phases are kept; the graph decides demand and order, and
   freshness is read from the last run and the plan (ADR 0021, written in S4).
5. **Provenance:** a reproducibility package (RO-Crate) per published generation (S11), not
   per-task lineage events.
6. **Coverage:** small bundled fixtures (S0b), and a coverage test over every registered
   indicator, in every methodology.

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
`wait_for_workflow`, `json`, `struct`, `contextmanager`, `Iterator`, `Path`, `Any`; remove
from the parity test the ones it no longer uses. Add:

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
        ["region", "r1", (0.1).hex(), None, None, "%", "ok", None, "numeric"]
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
out; the value type is kept, last in each row."""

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
    for (slug, mode, ftype, ref), row in values.items():
        _at, vtype, bits, text, js, unit, flag, conf, _lineage = row
        out.setdefault(f"{slug}|{mode}", []).append(
            [ftype, ref, _cell(bits), text, js, unit, flag, conf, vtype]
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

**Step 1: Write the failing tests.** Add `import math` and
`from tests._support.reference_values import compare, largest_ulps` to the test file's
imports, then append:

```python
def _region(value: float) -> dict:
    return summarize({("pop_x", "walk", "region", "r1"): _row(value)})


def test_identical_summaries_have_no_differences() -> None:
    assert compare(_region(0.1), _region(0.1), ulps=0) == {}


def test_a_region_value_within_the_allowed_ulps_is_equal() -> None:
    near = _region(math.nextafter(0.1, 1.0))
    assert compare(_region(0.1), near, ulps=4) == {}
    assert compare(_region(0.1), near, ulps=0) != {}
    assert largest_ulps(_region(0.1), near) == {"pop_x|walk": 1.0}


def test_a_digest_difference_names_the_slug() -> None:
    a = summarize(_values(SMALL_SLUG_ROWS + 5, first=0.5))
    b = summarize(_values(SMALL_SLUG_ROWS + 5, first=0.25))
    assert list(compare(a, b, ulps=4)) == ["big|walk"]
    assert "sha256 differs" in compare(a, b, ulps=4)["big|walk"]


def test_missing_and_new_slugs_are_reported() -> None:
    differences = compare(_region(0.1), summarize(_values(SMALL_SLUG_ROWS + 1)), ulps=0)
    assert differences["pop_x|walk"].endswith("missing")
    assert differences["big|walk"].endswith("new")
```

**Step 2: Run them and see them fail** (`ImportError: compare`).

**Step 3: Implement.** Add `import math` to the module's imports, then append:

```python
def _ulps(a: float, b: float) -> float:
    if a == b:
        return 0.0
    return abs(a - b) / math.ulp(max(abs(a), abs(b)))


def _row_ulps(a: list[Any], b: list[Any]) -> float:
    """How far apart two rows are, in ulps of their value; ``inf`` when
    anything else differs."""
    if a[:2] != b[:2] or a[3:] != b[3:]:
        return math.inf
    if a[2] is None or b[2] is None:
        return 0.0 if a[2] == b[2] else math.inf
    return _ulps(float.fromhex(a[2]), float.fromhex(b[2]))


def largest_ulps(
    expected: dict[str, dict[str, Any]], actual: dict[str, dict[str, Any]]
) -> dict[str, float]:
    """For each small slug in both, with as many rows in both, the largest
    difference between its values, in ulps."""
    out: dict[str, float] = {}
    for key in sorted(set(expected) & set(actual)):
        e, a = expected[key].get("values"), actual[key].get("values")
        if e is not None and a is not None and len(e) == len(a):
            out[key] = max((_row_ulps(x, y) for x, y in zip(e, a, strict=True)), default=0.0)
    return out


def _rows(entry: dict[str, Any]) -> int:
    return int(entry.get("rows", len(entry.get("values", []))))


def compare(
    expected: dict[str, dict[str, Any]], actual: dict[str, dict[str, Any]], *, ulps: int
) -> dict[str, str]:
    """What differs, per slug; empty when equal. ``ulps`` applies only to small
    slugs' numeric values."""
    within = largest_ulps(expected, actual)
    out: dict[str, str] = {}
    for key in sorted(set(expected) | set(actual)):
        if key not in actual:
            out[key] = f"{key}: missing"
        elif key not in expected:
            out[key] = f"{key}: new"
        elif key in within:
            if within[key] > ulps:
                out[key] = (
                    f"{key}: values differ by up to {within[key]:.0f} ulps: "
                    f"{expected[key]['values']} -> {actual[key]['values']}"
                )
        elif expected[key] != actual[key]:
            what = "sha256 differs" if "sha256" in expected[key] else "rows differ"
            out[key] = f"{key}: {what}; {_rows(expected[key])} -> {_rows(actual[key])} rows"
    return out
```

**Step 4: Run them and see them pass** (`9 passed`).

**Step 5: Commit.** `test: compare reference summaries, with ulps for region figures`

### Task 4: The reference-values test, and its regeneration

**Files:**
- Create: `tests/e2e/test_reference_values.py`
- Create: `tests/fixtures/reference_values/` (filled in Task 5)
- Modify: `Makefile` (target `reference-values`), `.gitignore` (`CHANGES.txt`)

**Step 1: Write the test.**

```python
"""Tier 5: every value of the reference project, against committed values.

The layout-parity test compares two runs of one commit; this compares a run
with the values committed in tests/fixtures/reference_values/, so a change
that moves a number fails here unless its regenerated values are committed
and reviewed. Regenerate with ``make reference-values``.

Values whose reduction depends on per-project order (region figures) are
compared within ULPS until design stage S9 orders every reduction; every other
value must keep its exact bits. The run uses the production configuration:
sample-point intermediates are not stored, as in a deployment."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings.examples import las_palmas_2025_reference_template
from tests._support.reference_project import read_reference_values, run_reference
from tests._support.reference_values import compare, largest_ulps, summarize

pytestmark = [pytest.mark.e2e, pytest.mark.pipeline, pytest.mark.timeout(1800)]

FIXTURES = Path(__file__).parents[1] / "fixtures" / "reference_values"
ULPS = 32  # the measured spread is about 15; exact from S9 on
UPDATE = os.environ.get("GHSCI_UPDATE_REFERENCE_VALUES") == "1"


@pytest.fixture(autouse=True)
def _production_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ghsci.imagery.sentinel2.search", lambda *_: [])
    monkeypatch.delenv("GHSCI_PERSIST_SAMPLE_GRAIN", raising=False)


# The default methodology on every value-path push; the other two are slow,
# like the parity test's, until S0b's shared reference run lifts the marks.
@pytest.mark.parametrize(
    "methodology",
    [
        pytest.param("legacy_v0", marks=pytest.mark.slow),
        "legacy_v4_16",
        pytest.param("v1", marks=pytest.mark.slow),
    ],
)
def test_the_reference_values_have_not_moved(tmp_path: Path, methodology: str) -> None:
    path = FIXTURES / f"{methodology}.json"
    if not UPDATE and not path.exists():
        pytest.fail(f"{path} is missing: run `make reference-values`")
    config = las_palmas_2025_reference_template(codename="lp-reference-values")
    body = config.model_copy(update={"methodology": methodology}).model_dump(
        mode="json", by_alias=True
    )
    data = tmp_path / "data"
    run_reference(data, str(uuid4()), body)
    values, _ = read_reference_values(data)
    actual = summarize(values)

    if UPDATE:
        old = json.loads(path.read_text()) if path.exists() else {}
        moved = compare(old, actual, ulps=ULPS)
        # Keep what moved only within the tolerance, so a regeneration rewrites
        # real moves and nothing else (fresh projects differ in the last bits).
        kept = {key: entry if key in moved else old[key] for key, entry in actual.items()}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(kept, indent=1, sort_keys=True) + "\n")
        with (FIXTURES / "CHANGES.txt").open("a") as changes:
            changes.writelines(f"{methodology} {moved[key]}\n" for key in moved)
        pytest.skip(f"wrote {path}; {len(moved)} indicator(s) moved")

    expected = json.loads(path.read_text())
    largest = max(largest_ulps(expected, actual).values(), default=0.0)
    print(f"{methodology}: largest region difference {largest:.0f} ulps")
    differences = compare(expected, actual, ulps=ULPS)
    assert not differences, (
        f"{len(differences)} indicator(s) moved under {methodology}:\n"
        + "\n".join(list(differences.values())[:20])
    )
```

**Step 2: Add the Makefile target** (near `test-e2e`, and add `reference-values` to
`.PHONY`), and `tests/fixtures/reference_values/CHANGES.txt` to `.gitignore`:

```make
# Regenerate the committed reference values (tests/fixtures/reference_values/),
# all three methodologies. Prints what moved beyond the tolerance.
reference-values:
	rm -f tests/fixtures/reference_values/CHANGES.txt
	GHSCI_UPDATE_REFERENCE_VALUES=1 $(PY) -m pytest -q -p no:benchmark -m "" \
	  tests/e2e/test_reference_values.py $(PYTEST_ARGS)
	@cat tests/fixtures/reference_values/CHANGES.txt 2>/dev/null || true
```

`-m ""` selects the slow parameters too.

**Step 3: Run without fixtures and see it fail fast.**
`.venv/bin/python -m pytest -q -p no:benchmark tests/e2e/test_reference_values.py -k legacy_v4_16`
fails at once with `…/legacy_v4_16.json is missing: run make reference-values`.

**Step 4: Commit.** `test: the reference project's values, compared across commits`

### Task 5: Generate, check and commit the reference values

**Step 1: Generate.** Run `make reference-values`. Expected: `3 skipped (wrote …)`, three
files under `tests/fixtures/reference_values/`, and every slug listed as new.

**Step 2: Check that a fresh project reproduces them.**

```
.venv/bin/python -m pytest -q -s -p no:benchmark -m "" tests/e2e/test_reference_values.py
```

- Expected: `3 passed`, each printing its largest region difference, at most 32 ulps. Put
  those three numbers in the commit message: they are the evidence for the tolerance.
- If a large slug (a digest) differs between the two fresh projects, its values depend on
  per-project order too. Make it keep its values instead of a digest (a set
  `ORDER_DEPENDENT` in `reference_values.py`, read by `summarize`), so it compares within
  the tolerance, and note it for S9.

**Step 3: Check that the fixtures catch a change.** Patch one kernel locally, for example
multiply `score_array`'s result by `1.0000001`, and run again. It should fail and name the
access slugs. Revert the patch.

**Step 4: Make a regeneration reviewable.** The repository has no protected branches
(ADR 0013), so a CODEOWNERS rule would not be enforced. Instead, a regeneration records what
moved beyond the tolerance in `CHANGES.txt`, and `make reference-values` prints it. A PR that
regenerates values pastes that list into its description, one line per moved indicator.

**Step 5: Commit.** `test: committed reference values for legacy_v0, legacy_v4_16 and v1`

### Task 5b: Every indicator has reference values, or a reason why not

**Files:**
- Create: `tests/fixtures/reference_values/EXCLUDED.toml` (empty at first)
- Create: `tests/unit/test_reference_values_coverage.py`

**Step 1: Create the empty `EXCLUDED.toml`, then write the test.**

```python
"""Tier 2: every registered indicator is covered by the committed reference
values in every methodology, or is listed in EXCLUDED.toml with the reason it
cannot be and the stage that will cover it."""

import json
import tomllib
from pathlib import Path

import pytest

from ghsci.indicators.registry import indicator_registry

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[1] / "fixtures" / "reference_values"
METHODOLOGIES = ("legacy_v0", "legacy_v4_16", "v1")


def _covered(methodology: str) -> set[str]:
    summary = json.loads((FIXTURES / f"{methodology}.json").read_text())
    return {key.split("|", 1)[0] for key in summary}  # keys are "slug|mode"


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_every_indicator_has_reference_values_or_a_reason(methodology: str) -> None:
    excluded = tomllib.loads((FIXTURES / "EXCLUDED.toml").read_text())
    for slug, entry in excluded.items():
        assert entry.get("reason", "").strip(), f"{slug}: an exclusion needs a reason"
        assert entry.get("until", "").strip(), f"{slug}: an exclusion needs a stage"
    registered = {spec.slug for spec in indicator_registry.all_specs()}
    covered = _covered(methodology)
    missing = registered - covered - set(excluded)
    assert not missing, f"{methodology}: no reference values, no exclusion: {sorted(missing)}"
    stale = set(excluded) & covered
    assert not stale, f"{methodology}: excluded but covered, remove: {sorted(stale)}"
```

**Step 2: Run it and see it fail,** listing the uncovered slugs per methodology.

**Step 3: Fill `EXCLUDED.toml`.** One table per slug, sorted:

```toml
[sp_distance_pt_osm_any_m]
reason = "intermediate: not stored in production mode"
until = "S8"
```

The expected families:
- the 23 sample-point intermediates (`until = "S8"`, when the reference reads the Parquet
  intermediates);
- custom-area indicators, urban heat, and green cover (`until = "S0b"`, the bundled
  fixtures);
- any other family the run shows, with its reason.

A slug computed under one methodology but not another is excluded with that reason.

**Step 4: Run it and see it pass; commit.**
`test: every indicator has reference values, or a recorded reason and stage`

### Task 6: `IndicatorRegistry.validate()`

**Files:**
- Modify: `src/ghsci/indicators/idl.py` (`RESULT_GRAINS`, the one grain list from now on)
- Modify: `src/ghsci/indicators/registry.py` (and its `__all__`)
- Modify: `src/ghsci/indicators/__init__.py` (call it at load)
- Test: `tests/unit/test_registry_validate.py`

**Step 1: Write the failing tests.**

```python
"""Tier 2: the catalog is checked as a whole when it loads."""

import pytest
from pydantic import BaseModel

from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.registry import (
    IndicatorRegistry,
    IndicatorRegistryValidationError,
    indicator_registry,
)

pytestmark = pytest.mark.unit


def _composite(
    registry: IndicatorRegistry,
    slug: str,
    depends_on: str,
    grain: str = "region",
    **spec: object,
) -> None:
    @indicator(
        slug=slug, name=slug, description="d", result_grain=grain,
        value_type="numeric", computation_kind="composite",
        inputs={"x": IndicatorResultInput(dependency_indicator_slug=depends_on)},
        **spec,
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


def test_a_parameter_model_must_forbid_extra_fields() -> None:
    class Loose(BaseModel):
        distance_m: int = 500

    registry = IndicatorRegistry()
    _composite(registry, "loose", depends_on="loose", parameters_model=Loose)
    with pytest.raises(IndicatorRegistryValidationError, match="extra fields"):
        registry.validate()
```

`@indicator` always registers in the process-wide registry (`decorator.py:398-401`), hence
the unregister and re-register. If the decorator itself rejects an unknown grain, drop that
test: the spec already enforces it, and likewise for the parameter-model test.

**Step 2: Run them and see them fail** (`ImportError: IndicatorRegistryValidationError`).

**Step 3: Implement.** In `idl.py`:

```python
RESULT_GRAINS: tuple[str, ...] = ("sample_point", "grid_cell", "region", "custom_area")
"""Every result grain. The other grain lists (metrics.py, _metric_labels.py,
city_profile.py) converge on this one in S12."""
```

In `registry.py`, add `IndicatorRegistryValidationError` and the method below, and list
both new public names in `__all__`. The grouped-grain rule reuses the finest-to-coarsest
order `metrics.py` already defines, and skips grains outside it.

```python
class IndicatorRegistryValidationError(ValueError):
    """The registered catalog is inconsistent; raised at load, naming every problem."""


def validate(self) -> None:
    """Whole-catalog rules that no single spec can check:
    - every dependency, ``output_of`` target and result grain exists;
    - no indicator depends on itself;
    - a grouped input is finer than its result grain;
    - parameter models forbid extra fields;
    - no input kind the engine cannot resolve (AssetInput, ParameterInput)."""
    from ghsci.indicators.metrics import _GRAIN_ORDER

    problems: list[str] = []
    specs = {spec.slug: spec for spec in self.all_specs()}
    for spec in specs.values():
        if spec.result_grain not in RESULT_GRAINS:
            problems.append(f"{spec.slug}: unknown grain {spec.result_grain!r}")
        if spec.output_of is not None and spec.output_of not in specs:
            problems.append(f"{spec.slug}: output_of {spec.output_of!r} is not registered")
        model = spec.parameters_model
        if model is not None and model.model_config.get("extra") != "forbid":
            problems.append(f"{spec.slug}: parameters model allows extra fields")
        for alias, inp in spec.inputs.items():
            kind = getattr(inp, "input_kind", None)
            if kind in ("asset", "parameter"):
                problems.append(f"{spec.slug}.{alias}: input kind {kind!r} is not resolvable")
            target = getattr(inp, "dependency_indicator_slug", None)
            if target is None:
                continue
            if target == spec.slug:
                problems.append(f"{spec.slug}.{alias}: depends on itself")
            elif target not in specs:
                problems.append(f"{spec.slug}.{alias}: depends on {target!r}, not registered")
            elif inp.grouped_by is not None:
                finer, coarser = specs[target].result_grain, spec.result_grain
                if finer in _GRAIN_ORDER and coarser in _GRAIN_ORDER and (
                    _GRAIN_ORDER[finer] >= _GRAIN_ORDER[coarser]
                ):
                    problems.append(f"{spec.slug}.{alias}: groups {finer} into {coarser}")
    if problems:
        raise IndicatorRegistryValidationError("; ".join(sorted(problems)))
```

Confirm the `input_kind` literals of `AssetInput` and `ParameterInput` in
`idl.py:283-300`. In `indicators/__init__.py`, after `_metric_publications()`, add
`indicator_registry.validate()`. "Every declared methodology rule and partition exists"
joins `validate()` in S3 and S7, when declarations exist.

**Step 4: Run the new tests, the unit tier, the linters and the type check.**

```
.venv/bin/python -m pytest -q -p no:benchmark tests/unit/test_registry_validate.py
make test-unit lint type-check
```

Expected: all pass. A failure in `test_the_builtin_catalog_is_valid` is a real catalog bug:
report it, don't relax the rule.

**Step 5: Add a CHANGELOG line, then commit.**
- CHANGELOG: `Indicators: the catalog is checked as a whole when it loads. Every project computes its indicators once more on its next run (this code is part of every indicator's identity).`
- Commit: `feat(indicators): the catalog is validated as a whole when it loads`

### Task 7: `build_builtin_registry()`

**Files:**
- Modify: `src/ghsci/indicators/registry.py` (and its `__all__`)
- Test: `tests/unit/test_registry_validate.py`

**Step 1: Write the failing test.** Add `build_builtin_registry` to the test file's import
from `ghsci.indicators.registry`, then append:

```python
def test_a_built_registry_holds_the_builtin_catalog_and_is_independent() -> None:
    built = build_builtin_registry()
    assert built is not indicator_registry
    assert {s.slug for s in built.all_specs()} == {s.slug for s in indicator_registry.all_specs()}
    some = next(iter(built.all_specs())).slug
    built.unregister(some)
    assert some in indicator_registry
```

This copies from the process-wide registry, so it proves independence, not completeness.
S0b's catalog roster snapshot is the independent check of what the catalog holds.

**Step 2: Run it and see it fail** (`ImportError: build_builtin_registry`).

**Step 3: Implement.**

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

**Step 4: Run it, then `make test-unit lint type-check`, and commit.**
`feat(indicators): build a fresh builtin registry instead of mutating the global one`

**S0a done when:**
- `make test-fast lint type-check` passes;
- `tests/e2e/test_reference_values.py` passes for all three methodologies;
- the coverage test passes, with every exclusion's reason and stage;
- the CHANGELOG says that every project recomputes once;
- the branch is pushed and the PR is opened by the owner.

---

## S0b: coverage and gates (PR 2)

This stage is planned in detail when S0a has merged. Its tasks and the outcome of each:

1. **Bundled fixtures.** Small, committed inputs that let the reference run reach the families
   S0a excluded:
   - Sentinel-2 tiles clipped to the reference area, served to the imagery loader by a stubbed
     catalogue (green cover, NDVI);
   - a custom-area layer of a few polygons;
   - a heat-enabled variant of the reference configuration.

   Outcome: `EXCLUDED.toml` holds only the sample-point intermediates (`until = "S8"`) and any
   slug with a stated reason and stage. The fixtures stay under a size budget stated in the
   PR.
2. **A stable export interface for reference values.**
   - A storage-interface method on both editions, `indicator_result.iter_current_values()`,
     yields (indicator, mode, feature type, record ref, computed at, value type, value,
     flag, unit, confidence, lineage) for the current scenario-free results.
   - `read_reference_values` uses it instead of SQL on `curated.*` tables, so S8's storage
     change cannot break the oracle. The parity test keeps working, since it reads
     `computed_at`.
   - The HTTP export (`indicator_results.py:416`) is per result set and carries neither
     record refs nor flags, so it cannot serve.

   Outcome: the same summaries, byte for byte, through the method as through the tables, on
   both editions.
3. **The same-database soundness gate,** `scripts/identity_soundness.py`, per methodology:
   1. take the base: main's post-merge reference database, cached by commit and lock-file
      hash (built in a temporary worktree when the cache misses);
   2. upgrade to the head on a copy of that data directory, and run, letting each node be
      reused;
   3. force a recompute of every loader and indicator;
   4. fail every slug that was reused in step 2 but whose recompute in step 3 differs.

   - Lock-file PRs run base and head in their own environments (`uv sync` per worktree).
   - "Value-path PR" is decided by path rules in `scripts/ci_changes.py`, independent of the
     closure under test.
   - **Report-only until S3**, which makes it a CI gate on value-path PRs (design §5). S6 and
     S14 extend "force" to structures and shared products as those appear.

   Outcome: on a no-op change it reports nothing; on a planted stale reuse (a kernel edited
   while its key is pinned) it fails and names the slug.
4. **One shared reference run per methodology.**
   - A CI job runs the reference project once per methodology and uploads the data
     directory.
   - The reference-values test reads it. The gate's step 3 doubles as that run on a
     value-path PR.
   - The layout-parity test keeps its own runs, because it patches the routing order and
     recomputes on the same project.
   - The `slow` marks on `legacy_v0` and `v1` in `tests/e2e/test_reference_values.py` are
     lifted here.

   Outcome: CI minutes for value-path PRs reported before and after, within the contract
   job's 25-minute timeout.
5. **Postgres nightly reference.** The reference-values test on the Postgres edition, nightly.
   Outcome: same summaries as DuckDB within the tolerance, or a recorded edition difference.
6. **Persisted intermediates, nightly, until S8.** A run with `GHSCI_PERSIST_SAMPLE_GRAIN=1`:
   - checks that every non-sample value matches the production-mode reference;
   - and covers the 23 sample-point intermediates with their own committed values.

   S8 retires both, with the override.
7. **Costs.** Written to `docs/` so every later stage states its cost:
   - hours to recompute every indicator, per project size: Las Palmas, Turin, and a
     London-scale project;
   - the row content hash of design §4.2: write overhead, and backfill time for the largest
     products at London scale.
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
13. **Production promotion waits for the value-path reference job** (design §5): the promote
    workflow requires its success on the commit it promotes.

**S0b done when:**
- every exclusion left names its stage;
- no test pins a catalog count;
- the invariants and budgets run in `make test-unit` within one minute;
- the soundness gate reports nothing on a no-op change and catches the planted stale reuse;
- all three methodologies run on value-path PRs within the CI timeout;
- costs are written down for the three project sizes.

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

**Step 1: Write the failing test.** Add `ResultSetNotRunningError` to the test file's
imports from `ghsci.storage.errors`, then add:

```python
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

**Step 2: Run it and see it fail.**

```
.venv/bin/python -m pytest -q -p no:benchmark tests/contract/test_indicator_report_serving_contract.py -k "cannot_be_completed"
```

Expected: the module errors with `ImportError: ResultSetNotRunningError`, because the class
does not exist yet. Once Step 3 adds the class and before it adds the guard, the same command
gives two failures (DID NOT RAISE), one per edition.

**Step 3: Implement.**
- **`errors.py`**, one class per stable code, as the module requires:

  ```python
  class ResultSetNotRunningError(StorageError):
      """A result set has left 'running'; a completion must not overwrite its outcome."""

      code = "result_set_not_running"
      status = 409
  ```

- **`docs/errors.md`**: a row, as `tests/unit/api/test_error_catalogue.py` requires for every
  code:

  ```
  | <a id="result_set_not_running"></a>`result_set_not_running` | 409 | A result set was completed after it had already finished; its first outcome stands. Raised inside the engine; no route answers it today. |
  ```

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

**Step 4: Run the test, the contract tier, the error catalogue and the worker tests.**

```
make test-contract
.venv/bin/python -m pytest -q -p no:benchmark tests/unit/api/test_error_catalogue.py
.venv/bin/python -m pytest -q -p no:benchmark tests/unit -k "worker or result_set"
.venv/bin/python -m pytest -q -p no:benchmark tests/integration -k "worker or result_set"
make lint type-check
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
- Test: `tests/unit/test_observability.py`, `tests/integration/test_orchestrator.py`

**Step 1: Write the failing tests.**

In `tests/unit/test_observability.py`, add `import contextvars` and
`from concurrent.futures import ThreadPoolExecutor` to the imports, add
`run_with_log_context` to the existing import from `ghsci.observability` (which already
brings `current_log_context` and `log_context`), then append:

```python
# Stands in for the Postgres connection the storage layer keeps in a context
# variable. Pool threads start empty in Python 3.12, so this guards against a
# future switch to copying the whole context.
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

In `tests/integration/test_orchestrator.py`, add a test built like
`test_parallel_dispatch_runs_independent_producers_concurrently_then_composite` (`:1003`): the
same project seeding, two test kernels and `indicator_max_workers=2`.
- Each kernel appends `current_log_context()` to a shared list.
- The phase runs inside `log_context(run_id="r-log", project_id=str(project_id))`, standing in
  for what the worker subprocess binds (`orchestration/worker.py:357-362`).
- Assert that every recorded context has `run_id == "r-log"`, the project id, and a
  `task_id`, and that the two task ids differ.

**Step 2: Run them and see them fail.** The unit tests fail with
`ImportError: run_with_log_context`. The integration test fails because the kernels' contexts
lack `run_id` and `task_id`.

**Step 3: Implement.** `current_log_context()` already returns a copy, so it is the capture.
The new function rebinds that copy, plus the task's own fields, in the pool thread. Add
`Callable` and `Mapping` to the `collections.abc` import, then:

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

A field in both `captured` and `fields` is a `TypeError`. The orchestrator never passes one
twice, and that is the right failure if it did.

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
needed. Each task is one indicator; its task record names it, so the slug is not bound
separately.

**Step 4: Run the tests, then the linters and the type check.**

```
.venv/bin/python -m pytest -q -p no:benchmark tests/unit/test_observability.py tests/integration/test_orchestrator.py
make lint type-check
```

**Step 5: Add a CHANGELOG line, then commit.**
- CHANGELOG: `Logs: every indicator log line now carries its run, project and task ids, so one run's indicators can be followed in the server log.`
- Commit: `fix(observability): indicator threads carry the run's log context and their task id`

**S1 done when:**
- `make test-fast test-integration lint type-check` passes on both editions;
- the reference values are unchanged;
- the CHANGELOG says that every project recomputes once (train 1).

---

## S2–S14: criteria now, detailed plans later

Every stage below also meets design §7:
- the soundness gate passes (from S3);
- Las Palmas and Turin are measured before and after;
- its detailed plan has a compatibility section: read-compatibility for one release, an N
  against N−1 test on the same database, the recompute and its release train, and the flag
  where there is one.

"Reference values unchanged" means every methodology, within 32 ulps for order-dependent
values until S9, exact after.

| Stage | Starts when | Done when (measured) | Compatibility |
|---|---|---|---|
| **S2** Scenarios out of the engine | S1 merged | No scenario parameter or branch remains in `indicators/`, `orchestration/`, or the result stores' write paths. Layer routes refuse `scenario_id` with a 422 that says scenarios are not computed. The scenario library code and data model stay, with their tests. Reference values unchanged. Engine lines reported. | Result sets with a scenario stay readable. Recomputes all under today's identity (train 1). |
| **S3** Identity | S2 merged | One key per node, with every term of design §4.2, computed when the node is ready. The closure walk stops at the exclusion list (`methodology.py`, `registry.py`, `metrics.py`, the facade, the inactive adapter among them), and editing one family module recomputes that family only (tested). Libraries: direct imports plus the curated native list, the rest recorded. Engine and platform terms. Declared methodology rules, enforced by the view (`UndeclaredRuleError`, not an `AttributeError`; whole-object operations raise; `version` hidden); every consumer of a shared structure declares its builder's rules, checked at load; rules read outside `ctx.methodology` routed through the view or parameters. Value-path code moved out of `worker.py`. Row content hashes (BLAKE2b, written by the writers) backfilled; partition digests per whole type, and per relationship kind; file products by member checksums. Terms stored; every recompute records `recompute_reason`. Row and audit fingerprints deleted. One schema version. Tested: a log edit in `worker.py` and an `osmium` bump recompute 0 indicators; an identical loader rerun recomputes nothing. The one-time perturbation test passes. The soundness gate is a CI gate on value-path PRs, per methodology. A pre-warm command recomputes a project ahead of its users. Reference values unchanged. | Everything recomputes once, ending train 1; one release reads the old key form. Hours stated. |
| **S4** The graph as a projection | S3 merged | `ghsci.graph`: `NodeId` (in a leaf module) and `reads()` for source, loader, data-product, structure, indicator and output nodes, ordered by `graphlib`. Feasibility and indicator-to-indicator edges equal today's planner (tested); the task DAG is superseded, not reproduced. `produces_*` computed from loader parameters (`raster_grid`, `greenness`) and verified both ways. Sources have ids (GTFS by content, imagery by STAC item) and an optional observe step. File-backed features store relative, content-addressed locators. A requested output that cannot be computed is an incident with a reason. Predicted marks in three states; the run manifest stores predicted and final marks; preview and freshness read the last manifest and the plan, and freshness requires the published generation to hold the run's results. `GET /api/v1/projects/{id}/graph?target=<slug>` returns an indicator's chain with keys, digests, marks and reasons (engine versions for administrators only), tested for `pop_pct_access_500m_pt_any_score` down to its sources. ADR 0021 amends ADR 0003 (D5, D10, D11) and ADR 0016; the import contract is updated. | No values move. |
| **S4b** Graph view | S4's endpoint merged | The indicator page draws its chain (nodes, keys, marks, reasons), and offers it as a list as well as a drawing. Component tests and a journey. | — |
| **S5** Executor | S4 merged | `run_phase` is the only entry. `Orchestrator` is split into node steps of at most 60 lines, and no engine function exceeds 150. Each node is decided when `graphlib` releases it. `TaskRecord` is written for every node. Resume re-plans under the same code and cancels orphaned tasks; a deploy supersedes the run. The worker job carries the phase version, which selects the executor. Invariant tested: final marks equal what ran, and every predicted `reuse` is a final `reuse`. | A new phase version (ADR 0003 D11); the old one kept while any run references it (train 2). |
| **S6** Structures and CPU budget | S5 merged | Order-stable tile aggregates first, in both editions, tested at 1 and 8 threads. The 6 kinds of shared structure are declared nodes with their own parameters (`NodeId.params`) and rules, keys and task records, built once per run and released when their last consumer finishes; the scheduler prefers consumers of built structures. Budgets cover structures built. `executor.cpus` (`os.process_cpu_count()` on 3.13+, affinity or `cpu_count` on 3.12) is divided among indicator workers, reach workers and DuckDB threads. The gate forces structures. Turin and London-scale peak memory and wall time before and after; structure persistence decided on these numbers; Postgres workers revisited. | Persistence behind a flag (train 2). |
| **S7** Reading | S6 merged | Every input kind is a module with `reads` and `read`. Inputs gain partition selectors, pushed into the ports. Ports are scoped to the node and raise `UndeclaredReadError`; the node's rule view reaches `read`. The ports the engine reads through return Arrow, geometry as binary WKB; each edition's adapter keeps its SQL. `InputResolver` is deleted. No kernel holds a database handle (import contract). Perturbation contract tests per input kind and edition. Tested: a new pharmacy recomputes only pharmacy access. The DuckDB lock is kept. | Train 2. |
| **S8** Writing and storing | S7 merged | `ResultBatch` is the only write path, and the grid tail is vectorized. Intermediates are Parquet in the existing artifact cache, per project, values keyed by feature id, no geometry, read with pyarrow in both editions, and no thunks left. Pins: published generations and running plans pin what they reference, and both prunes skip pinned artifacts (tested by pruning during a run and after a publish). `ResultStoreCore` holds the shared store logic. Postgres keeps its transports and per-write `ANALYZE`; result writes adopt the `COPY`/`unnest` predicate if measured faster. The persisted-mode override and its nightly are retired, and the reference values read the intermediates, emptying their exclusions. Las Palmas and Turin measured before and after. | Reuse requires the intermediate to be present; result sets without one recompute once (train 2). |
| **S9** Reduction | S8 merged | The `reduction` rule covers every reduction, and rollup arithmetic exists once per rule. `exact` is measured at London scale (1.6M points) before adoption. Legacy reductions are ordered by `(source_record_ref, feature id)`. `v1` and the affected legacy reference values are regenerated, the moved slugs are listed in the PR and signed off by the owner, and from then on every value compares exactly. Region figures are identical across fresh projects (tested). | The one signed-off last-bit move; a CHANGELOG entry (train 3). |
| **S10** Checks | S8 merged | Declared assertions with severities, attached to the node they check (design §4.8): product checks as one aggregate query per product through its port; result checks on the in-memory batch. Outcomes keyed by node digest and check definition, so a new or tightened check re-runs on reused products. A node whose check blocks is never reused, and its consumers are marked. | Warn-only for one release, then blocking (train 3). |
| **S11** Reproducibility package | S4 and S8 merged | Each published generation can be downloaded as a detached RO-Crate 1.3 (Workflow Run Crate profiles), built on request from its members' stored key terms, with manifests kept while referenced. OSM is identified by extract checksum and replication sequence number. Validated in a test: the RO-Crate validator for the Workflow and Process Run Crate profiles, our own checks for Provenance Run Crate. | Train 3. |
| **S12** Authoring | S9 merged | `FamilyRow`, shared inputs, `pt_any` as a combination, derived rollup metadata, typed methodology access, one grain enum, dead surfaces removed, docs generated from the catalog. A new routed destination is 2 edits plus one regeneration (tested by adding one in a test registry). | Train 3. |
| **S13** Demand-driven preparation | S4 and S12 merged | Loaders run on the graph's edges (closed PR #423 revisited), and only those the requested outputs need. Map layers and the report are declared demands. Products are kept when a demand is toggled off, and retired when their source is removed, as today. Measured: loaders run and downloads made for a project with indicators disabled, before and after. | Behind a flag, with a dry-run report first (train 4). |
| **S14** Shared prepared products | S13 merged | Products whose key has no project term and whose sources are all public are kept in a shared tier of the artifact cache: OSM clip and parse per extract and area, NDVI and heat composites, GTFS stats. Uploads never qualify (tested). The same product reached from two projects has one key (tested). The gate forces shared products. Measured: a second project over the same area prepares none of them again. Cache budget and eviction are reported. | Behind a flag (train 5). |

Each stage's detailed plan is written when it starts, from the code as it is then, in the
same task format as above.
