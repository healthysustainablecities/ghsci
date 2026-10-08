"""Tier 2 — documentation <-> code parity for facts a reader would act on.

Same contract as ``test_loader_spec_parity.py``, applied to prose: a number or
an environment-variable name in the docs is a claim about the code, and a stale
claim is worse than a missing one because a reader has no way to tell.

Three claims are checked, chosen because each had silently drifted and each is
actionable by a reader:

1. **The indicator count.** Living docs quoted 45, 52 and 53 while the registry
   held 49.
2. **Environment-variable names.** ``DeploymentConfig`` uses
   ``extra="forbid"``, so a documented variable naming an unknown *field* is a
   startup crash for whoever copies it. Worse, an unknown *section* — the docs
   carried ``GHSCI_LOG__LEVEL``, whose section is ``logging`` — is silently
   ignored, so the reader gets no error and no effect.
3. **API paths.** ``12_ORCHESTRATION.md`` specified six ``/api/v1/runs/*``
   endpoints, every one of which had been removed by ADR 0003. A documented
   endpoint that 404s is the most expensive kind of stale doc, because the
   reader assumes their own request is malformed.

Scoped to the living documentation set. Planning and review documents are
point-in-time records and are allowed to describe the code as it was.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import ghsci.indicators.builtins  # noqa: F401  — registers the builtin catalog
from ghsci.indicators.registry import indicator_registry
from ghsci.settings import DeploymentConfig

REPO_ROOT = Path(__file__).resolve().parents[2]

# Documentation that describes the CURRENT system. Anything not listed here
# (M*_PLAN.md, ARCH_REVIEW_*, ARCH_REMEDIATION_*, docs/adr/) is a historical
# record and deliberately out of scope.
LIVING_DOCS: list[Path] = [
    REPO_ROOT / "README.md",
    REPO_ROOT / "INSTALL.md",
    REPO_ROOT / "docs" / "DEPLOY.md",
    REPO_ROOT / "docs" / "architecture" / "README.md",
    REPO_ROOT / "docs" / "architecture" / "CONFIGURATION_REFERENCE.md",
    REPO_ROOT / "docs" / "architecture" / "07_INDICATOR_ARCHITECTURE.md",
    REPO_ROOT / "docs" / "architecture" / "11_INDICATOR_CATALOG.md",
    REPO_ROOT / "docs" / "architecture" / "17_API_DESIGN.md",
    REPO_ROOT / "docs" / "architecture" / "12_ORCHESTRATION.md",
    REPO_ROOT / ".env.example",
    *sorted((REPO_ROOT / "docs" / "runbooks").glob("*.md")),
]

OPENAPI = REPO_ROOT / "openapi.json"

# `/api/v1/...` inside backticks. At least one character must follow the version
# prefix: the docs also discuss `/api/v1/` as the version prefix itself, which is
# not an endpoint and has nothing to match in the contract.
# The docs write paths both bare (`` `/api/v1/x` ``) and with the verb inside the
# backticks (`` `POST /api/v1/x` ``). Both forms must be seen: missing the second
# made a two-path row look like a one-path row, and the verb from the first path
# was then wrongly attributed to the second.
_API_PATH = re.compile(
    r"`(?:(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+)?"
    r"(/api/v1/[A-Za-z0-9_{}\-][A-Za-z0-9_{}/\-]*)`"
)

# An HTTP verb stated near a path — as a table cell (`` `GET` ``) or inline
# (``GET /api/v1/...``). Uppercase-anchored so English prose ("get the region")
# is not read as a method.
_METHOD_TOKEN = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b")
_HTTP_METHODS = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
)

# "55 slugs", "55 indicators", "**55 slugs**" — the forms the living docs use.
_COUNT_CLAIM = re.compile(r"\*{0,2}(\d+) (?:slugs|indicators)\b")

# Whole-catalog claims only. The docs also count SUBSETS legitimately — "8 slugs"
# for one parameter model, "13 indicators" in a family — and those must not be
# rewritten to the catalog total. No subset in these documents reaches 20, and
# the catalog has not been below it since M9, so the threshold separates them
# without the test having to parse what each sentence is about.
_SUBSET_CEILING = 20

# Only fully-qualified section+field references. A bare `GHSCI_CODE_VERSION` is
# read by ghsci.code_version, not by DeploymentConfig, and has no nested form.
_ENV_REF = re.compile(r"GHSCI_([A-Z0-9]+)__([A-Z0-9_]+)")

# Documentation that teaches by counter-example — "GHSCI_LOG__LEVEL sets nothing"
# — must be able to name the broken variable. A line saying so is not a
# recommendation, so it is exempt.
# A doc may also name an endpoint precisely to record that it is GONE. Doc 12's
# status table and superseded-section notes do exactly that.
_REMOVED_ENDPOINT = re.compile(
    r"removed|superseded|no longer exist|does not exist|historical|never shipped|"
    r"planned|not yet implemented|not yet routed|not built|target surface|reserved",
    re.I,
)


def _exemption_units(text: str) -> list[str]:
    """Split a document into the units an exemption applies to.

    Prose is judged per paragraph, because a disclaimer and the thing it
    disclaims are routinely wrapped onto different lines. **Table rows are
    judged individually**, because a table has no blank lines in it: a single
    row marked "planned" would otherwise exempt every other row in the same
    table, including the live ones the check exists to protect.
    """
    units: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        rows = [ln for ln in block.splitlines() if ln.lstrip().startswith("|")]
        if rows:
            units.extend(rows)
            units.append("\n".join(ln for ln in block.splitlines() if ln not in rows))
        else:
            units.append(block)
    return units


_COUNTER_EXAMPLE = re.compile(
    r"silently ignored|IGNORES|startup failure|no such|not a valid|inert|"
    r"ValidationError|fails silently|does nothing",
    re.I,
)


def _registered_slug_count() -> int:
    return len(indicator_registry.to_manifest().definitions)


@pytest.mark.unit
@pytest.mark.parametrize("doc", LIVING_DOCS, ids=lambda p: str(p.name))
def test_indicator_counts_match_the_registry(doc: Path) -> None:
    """A living doc may omit the catalog size, but may not misstate it."""
    expected = _registered_slug_count()
    text = doc.read_text(encoding="utf-8")

    wrong: list[str] = []
    for line in text.splitlines():
        for match in _COUNT_CLAIM.finditer(line):
            claimed = int(match.group(1))
            if claimed >= _SUBSET_CEILING and claimed != expected:
                wrong.append(f"{match.group(0)!r} in: {line.strip()[:110]}")

    assert not wrong, (
        f"{doc.relative_to(REPO_ROOT)} states an indicator count that is not "
        f"{expected} (the registry's). Update the doc, or this test:\n  "
        + "\n  ".join(wrong)
    )


@pytest.mark.unit
@pytest.mark.parametrize("doc", LIVING_DOCS, ids=lambda p: str(p.name))
def test_documented_env_vars_resolve_to_real_settings(doc: Path) -> None:
    """Every ``GHSCI_<SECTION>__<FIELD>`` in a living doc must exist.

    A wrong FIELD crashes startup for anyone who copies it; a wrong SECTION is
    accepted and does nothing, which is harder to notice and worse.
    """
    sections = DeploymentConfig.model_fields
    text = doc.read_text(encoding="utf-8")

    # Per PARAGRAPH, not per line: a counter-example and the disclaimer that
    # makes it one are routinely wrapped onto different lines, and a per-line
    # test would flag the very sentence warning you off the variable.
    referenced: set[tuple[str, str]] = set()
    for block in re.split(r"\n\s*\n", text):
        if _COUNTER_EXAMPLE.search(block):
            continue
        referenced.update(m.groups() for m in _ENV_REF.finditer(block))

    bad: list[str] = []
    for section, field in referenced:
        section_key = section.lower()
        if section_key not in sections:
            bad.append(
                f"GHSCI_{section}__{field}: no '{section_key}' section "
                f"(known: {', '.join(sorted(sections))}). "
                "pydantic-settings IGNORES this silently."
            )
            continue
        # The FIELD half may itself be a nested path — pydantic-settings
        # splits on every ``__`` (env_nested_delimiter), so
        # ``GHSCI_STORAGE__POOL__MAX_SIZE`` resolves storage.pool.max_size.
        # Walk it the same way; stopping at the first ``__`` rejected every
        # documented pool setting as a field named 'pool__max_size'.
        annotation = sections[section_key].annotation
        path = field.lower().split("__")
        for depth, segment in enumerate(path):
            known = getattr(annotation, "model_fields", {})
            if segment not in known:
                where = ".".join([section_key, *path[:depth]])
                bad.append(
                    f"GHSCI_{section}__{field}: '{where}' has no "
                    f"'{segment}' field. extra='forbid' makes this a "
                    "STARTUP FAILURE."
                )
                break
            annotation = known[segment].annotation

    assert not bad, f"{doc.relative_to(REPO_ROOT)} documents unusable env vars:\n  " + (
        "\n  ".join(bad)
    )


@pytest.mark.unit
@pytest.mark.parametrize("doc", LIVING_DOCS, ids=lambda p: str(p.name))
def test_documented_api_paths_exist_in_the_contract(doc: Path) -> None:
    """Every ``/api/v1/...`` path a living doc names must be in ``openapi.json``.

    Matched against the committed contract rather than a running app: the
    contract is regenerated by ``make generate-api``, so it is the same artifact
    the frontend client is built from, and the check needs no server.

    Path *parameter names* are normalised away — a doc writing ``{id}`` where the
    route declares ``{project_id}`` is documenting the right endpoint.

    **The method is checked too, where the doc states one.** Path-only matching
    passed a table row documenting ``GET …/indicator-results`` when that path
    exists but is ``DELETE``-only — a reader following it gets a 404 from an
    endpoint the check called present.
    """
    spec = json.loads(OPENAPI.read_text(encoding="utf-8"))
    methods_by_path: dict[str, set[str]] = {
        re.sub(r"\{[^}]+\}", "{}", p).rstrip("/"): {
            m.upper() for m in ops if m.lower() in _HTTP_METHODS
        }
        for p, ops in spec["paths"].items()
    }

    missing: list[str] = []
    for block in _exemption_units(doc.read_text(encoding="utf-8")):
        if _COUNTER_EXAMPLE.search(block) or _REMOVED_ENDPOINT.search(block):
            continue
        stated = {m.group(1).upper() for m in _METHOD_TOKEN.finditer(block)}
        paths = {m.group(1) for m in _API_PATH.finditer(block)}
        # Bind a method to a path only when the unit names exactly ONE of each.
        # A row like "POST …/workflow-runs | client polls …/workflow-state"
        # states one verb but two paths, and the verb belongs to the first —
        # guessing which would invent failures rather than find them.
        check_method = len(stated) == 1 and len(paths) == 1
        for path in paths:
            key = re.sub(r"\{[^}]+\}", "{}", path).rstrip("/")
            served = methods_by_path.get(key)
            if served is None:
                missing.append(f"{path} — no such path")
            elif check_method and not (stated & served):
                missing.append(
                    f"{path} — documented as {next(iter(stated))}, "
                    f"served as {'/'.join(sorted(served))}"
                )

    assert not missing, (
        f"{doc.relative_to(REPO_ROOT)} documents endpoints that do not match "
        f"openapi.json (regenerate with `make generate-api`, or fix the doc):\n  "
        + "\n  ".join(sorted(set(missing)))
    )
