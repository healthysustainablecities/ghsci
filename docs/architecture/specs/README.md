# Component specifications

This directory holds **per-component specification documents** — one
Markdown file per builtin loader class (and, over time, other decorated
classes). A specification is the *normative* description of a component:
what it must do, what it consumes and produces, every configuration knob,
and its validation gates. The class is expected to **mimic its spec
closely** — section by section.

## Why this exists alongside the numbered architecture docs

The numbered docs in [`docs/architecture/`](../) are organised **by
concern**: [`05_DATA_PIPELINE.md`](../05_DATA_PIPELINE.md) is the loader
*contract* (the shape every loader obeys); [`LOADER_CONFIGURATION.md`](../LOADER_CONFIGURATION.md)
is a recipe cookbook. Neither documents an individual loader end to end.

These spec files are organised **by component**. They do **not** join the
numbered sequence — they are a separate layer that cross-links the
by-concern docs. Read the numbered docs to learn the contract; read a spec
file to learn one loader.

## Structure of a spec file

Every spec file has two parts (see [`SPEC_TEMPLATE.md`](SPEC_TEMPLATE.md)):

1. A **YAML front-matter block** — the machine-checkable facts.
2. **Eight required prose sections** in a fixed order — Purpose, Identity,
   Configuration parameters, Behavior, Validation & expectations, Error
   conditions, Legacy parity, References — plus **two optional sections**,
   Design rationale & modularity and Status & roadmap.

The prose sections are structurally isomorphic to the class:

| Spec section | Class element it mirrors |
| ------------ | ------------------------ |
| Identity | the `@source_loader` decorator metadata |
| Configuration parameters | the `*LoaderParams` Pydantic model |
| Behavior | `derive()` / the `transformation_steps` chain |
| Validation & expectations | the `*Expectations` (`ExpectationSet`) class |

## Drift control — the parity test

The front matter is a **contract enforced by CI**.
[`tests/unit/test_loader_spec_parity.py`](../../../tests/unit/test_loader_spec_parity.py)
parses each spec's front matter and asserts every key equals the value
derived from the loader's `__loader_spec__`, its `parameters_model`, and
its `expectation_set`. A spec cannot silently fall out of sync with its
class — if the code changes and the spec does not (or vice versa), the
test fails.

Comparison rules:

- `transformation_steps` is **order-significant** — compared as a list.
- `upstream_loaders`, `optional_upstream_loaders`, `produces_*`,
  `parameters_fields`, `expectation_fields` are compared as **sets**.
- `parameters_fields` / `expectation_fields` record the **field names** of
  the Pydantic models, not the model classes.

The same test also asserts there are no orphan spec files: the set of
`*.md` files under `loaders/` must equal the set of builtin loaders'
integration roles.

## Spec-first authoring

A spec may be written **ahead of the code** — to capture an intended design
before it is built. The front matter, however, only ever describes
**shipped** code (it is the parity-test contract), so forward-looking
content lives in the prose, tagged `Planned`:

- mark planned `kind` values or parameters with a `Status` column / a
  `Planned` tag in the §3 Configuration table;
- keep a §10 "Status & roadmap" table of `Shipped` vs `Planned`
  capabilities.

This lets a spec lead the implementation without ever breaking CI: the
parity test passes because the front matter still matches the code, while
the prose records where the loader is headed. When a `Planned` capability
ships, move it to `Shipped` and — if it added a parameter — update the
model and the front matter together in that PR.

## The discipline ("from now on")

When you add or change a builtin loader:

1. If adding a loader, copy [`SPEC_TEMPLATE.md`](SPEC_TEMPLATE.md) to
   `loaders/<integration_role>.md` and fill every section.
2. If changing a loader's role, upstreams, parameters, produced types, or
   expectations, update its spec file **in the same PR**.
3. Run `make test-unit` — `test_loader_spec_parity.py` must pass before merge.

The spec filename is the loader's `integration_role` (e.g. `region.md`,
`raster_grid.md`, `sample_points.md`).
