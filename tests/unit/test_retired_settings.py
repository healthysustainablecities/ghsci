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

from ghsci.api.app import create_app_from_deployment
from ghsci.api.startup_checks import reject_names_that_set_nothing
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


@pytest.mark.parametrize(
    "name",
    [
        "GHSCI_NOT_A_SECTION__FIELD",
        "GHSCI_STORGE__DATA_DIR",
        "GHSCI_AUTH_MODE",
        "GHSCI_STORAGE_DATA_DIR",
    ],
)
def test_a_variable_that_would_set_nothing_stops_startup(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """`pydantic-settings` nests `GHSCI_<x>__<y>` only when `<x>` is a declared
    section, so a misspelled section, or one underscore written for two, never
    reaches the model: `GHSCI_AUTH_MODE=enforced` left sign-in off, in silence.
    """

    monkeypatch.setenv(name, "1")

    with pytest.raises(ValueError, match=f"{name} sets nothing"):
        create_app_from_deployment()


def test_variables_of_other_parts_of_the_app_are_left_alone() -> None:
    reject_names_that_set_nothing(
        ("GHSCI_AUTH_SENTINEL", "GHSCI_APP_DIR", "GHSCI_TEST_POSTGRES_DSN", "PATH")
    )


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
