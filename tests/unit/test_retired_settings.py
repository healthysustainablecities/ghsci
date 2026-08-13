"""Tier 2 — a retired setting must not take a deployment down.

`DeploymentConfig` is `extra="forbid"`, which is the right answer for a typo:
a misspelled knob that silently does nothing is worse than a refusal. It is the
wrong answer for a knob this project itself removed. The operator did nothing
except keep a `.env` written before the removal, and refusing turns their next
deploy into an outage.

That happened. `GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES` outlived the seeded
example it controlled, and the first deploy after the removal crash-looped the
API 113 times behind a 502 before anyone read a log.
"""

from __future__ import annotations

import logging

import pytest

from ghsci.settings.deployment import _RETIRED_SETTINGS, DeploymentConfig

pytestmark = pytest.mark.unit


def test_a_retired_setting_is_ignored_rather_than_fatal(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES", "true")

    with caplog.at_level(logging.WARNING, logger="ghsci.settings"):
        config = DeploymentConfig()

    # It loads, and the rest of the section is untouched.
    assert config.executor.cpu_workers >= 1
    assert not hasattr(config.executor, "seed_builtin_examples")
    # ...and it says so, because the line is dead weight they should delete —
    # on their schedule, not in the middle of a deploy.
    assert "seed_builtin_examples" in caplog.text
    assert "retired" in caplog.text


def test_a_typo_is_still_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole point of `extra="forbid"`, and the thing the fix must not cost.

    A near-miss on a real field is the case that matters: it is the one a
    permissive settings model accepts and then ignores forever.
    """

    monkeypatch.setenv("GHSCI_EXECUTOR__CPU_WORKERZ", "4")

    with pytest.raises(ValueError, match="cpu_workerz"):
        DeploymentConfig()


def test_an_unknown_section_is_silently_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Documented because it is surprising, and NOT changed here.

    `extra="forbid"` catches an unknown FIELD inside a known section, but an
    unknown section never reaches the model at all — `pydantic-settings` only
    nests a `GHSCI_<x>__<y>` variable when `<x>` is a declared section, so
    `GHSCI_NOT_A_SECTION__FIELD` is discarded before validation. A whole
    mistyped section is therefore accepted in silence.

    Pre-existing behaviour, verified against the parent commit. Pinning it here
    so the gap is a known one rather than a discovery during the next outage.
    """

    monkeypatch.setenv("GHSCI_NOT_A_SECTION__FIELD", "1")

    DeploymentConfig()  # no raise


def test_every_retired_name_is_really_gone() -> None:
    """A name may only be retired once it no longer exists as a field.

    Otherwise the entry silently shadows a live setting: the value would be
    stripped before validation and the field would fall back to its default,
    which is a far worse failure than the one this table prevents.
    """

    sections = DeploymentConfig.model_fields
    for section, names in _RETIRED_SETTINGS.items():
        assert section in sections, f"retired section {section!r} is not a section"
        annotation = sections[section].annotation
        assert annotation is not None
        live = set(annotation.model_fields)  # type: ignore[union-attr]
        assert not (names & live), (
            f"{section}: {sorted(names & live)} is listed as retired but still exists"
        )
