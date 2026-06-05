<!--
SPEC TEMPLATE — copy this file to docs/architecture/specs/loaders/<integration_role>.md
when adding a builtin loader, then fill every section.

A loader specification has two parts:

1. A YAML front-matter block (between the `---` fences) holding the
   machine-checkable facts. `tests/unit/test_loader_spec_parity.py` parses
   this block and asserts every key equals the value derived from the
   loader's `@source_loader` decorator, its `*LoaderParams` model, and its
   `*Expectations` class. If they drift, CI fails.

2. Eight prose sections (fixed order) that a human reads. The class is
   expected to mimic this prose closely: the decorator -> Identity,
   the params model -> Configuration parameters, `derive()` -> Behavior,
   the `ExpectationSet` -> Validation & expectations.

Front-matter rules (see specs/README.md for the rationale):
  - `transformation_steps` is ORDER-significant — list it in execution order.
  - every other list (`upstream_loaders`, `produces_*`, `parameters_fields`,
    `expectation_fields`) is compared as a SET — order is free, but list
    every member exactly once.
  - `parameters_fields` = the field names of the `*LoaderParams` model.
  - `expectation_fields` = the field names of the `*Expectations` class,
    including the four inherited from `ExpectationSet`
    (`suite_failure_threshold`, `expected_min_features`,
    `expected_min_observations`, `expected_min_relationships`).

Spec-first / status convention:
  A spec MAY describe behavior that is not yet implemented (spec-first
  authoring). The front matter must ALWAYS describe only shipped code — it
  is the contract the parity test enforces, so a planned parameter is NOT
  listed in `parameters_fields` until it lands on the model. Planned
  behavior lives in the PROSE, tagged `Planned`:
  - mark planned `kind` values / parameters with a `Status` column or an
    explicit `Planned` tag in the §3 Configuration table;
  - keep a §10 "Status & roadmap" table listing what is shipped vs planned.
  When a planned capability ships, move it to `Shipped`, update the prose,
  and — if it adds a parameter — add the field to the model AND to this
  front matter in the same PR.

Sections 1-8 are required. Sections 9-10 are OPTIONAL — include them when
the loader has a design decision worth recording or planned work to track.

Delete this comment block in the real spec file.
-->
---
loader_class: ExampleLoader
module: ghsci.loaders.builtins.example
integration_role: example
provider: derived
standardized_contract: vector_v1
transformation_steps: [derive]
upstream_loaders: [region]
optional_upstream_loaders: []
produces_feature_types: [example]
produces_relationship_kinds: []
produces_observation_keys: []
parameters_model: ExampleLoaderParams
parameters_fields: [feature_type_id, region_record_ref]
expectation_set: ExampleExpectations
expectation_fields:
  [
    suite_failure_threshold,
    expected_min_features,
    expected_min_observations,
    expected_min_relationships,
  ]
---

# ExampleLoader specification

## 1. Purpose

One paragraph: what this loader is responsible for and why it exists.
Lift this from the loader's module docstring — the spec and the docstring
should say the same thing.

## 2. Identity

Restates the `@source_loader` decorator metadata in prose:

- **Integration role** — `example`
- **Provider** — `derived` (or an external provider name, e.g. `OpenStreetMap`)
- **Standardized contract** — `vector_v1`
- **Required upstreams** — `region`
- **Optional upstreams** — none
- **Produces** — feature type(s) `example`; relationship kinds …; observation keys …

## 3. Configuration parameters

One row per field of the `*LoaderParams` model. Keep the `Field` column in
sync with `parameters_fields` in the front matter.

| Field | Type | Default | Required when | Semantics |
| ----- | ---- | ------- | ------------- | --------- |
| `feature_type_id` | `str` | — | always | The pre-registered `feature_type.id`. |
| `region_record_ref` | `str` | `project_region` | — | Upstream region key to read. |

## 4. Behavior

Numbered steps describing what `derive()` (or the `raw_fetch` /
`standardize_*` / `to_curated` chain) does. The step list should mirror
`transformation_steps` and the structure of the loader's main method.

1. …
2. …

## 5. Validation & expectations

The `*Expectations` gates and why each exists.

- `expected_min_features` — …
- `suite_failure_threshold` — …

## 6. Error conditions

What the loader raises, and when. Name the exception types and the
mis-configuration that triggers each.

## 7. Legacy parity

How this loader maps to legacy GHSCI v0 behavior — YAML keys reproduced,
parity knobs, and the modern-vs-legacy default. Omit if not applicable.

## 8. References

- [`05_DATA_PIPELINE.md`](../../05_DATA_PIPELINE.md) — the loader contract
- [`LOADER_CONFIGURATION.md`](../../LOADER_CONFIGURATION.md) — configuration recipes
- Other numbered architecture docs as relevant.

## 9. Design rationale & modularity

*Optional.* Record the non-obvious design decisions that shaped this
loader — why it is structured the way it is, the patterns it follows, and
the alternatives that were considered and rejected. Include this section
when a reader would otherwise ask "why isn't this done differently?".

## 10. Status & roadmap

*Optional.* A short table of capabilities and their status (`Shipped` /
`Planned`), so spec-first content (see the status convention above) is
tracked and not lost. Include this section whenever the spec describes any
`Planned` behavior.

| Capability | Status | Notes |
| ---------- | ------ | ----- |
| … | Shipped | … |
| … | Planned | … |
