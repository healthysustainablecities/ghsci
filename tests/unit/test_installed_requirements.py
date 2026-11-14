"""The startup check of the installed packages against ghsci's requirements."""

from __future__ import annotations

from collections.abc import Callable
from importlib import metadata
from pathlib import Path

import pytest

from ghsci import installed_requirements as R


def _versions(**installed: str) -> Callable[[str], str | None]:
    return lambda name: installed.get(name.replace("-", "_"))


def test_a_package_older_than_required_is_named_with_both_versions() -> None:
    """The case that prompted the check: gtfs-kit bumped, the environment not synced."""
    unmet = R.unmet_requirements(["gtfs-kit>=14.0.0"], _versions(gtfs_kit="13.0.1"))
    assert unmet == ["gtfs-kit: 13.0.1 installed, needs >=14.0.0"]


def test_an_exact_pin_and_a_satisfied_range_pass() -> None:
    requirements = ["duckdb==2.0.0", "pydantic[email]>=2.13.0"]
    installed = _versions(duckdb="2.0.0", pydantic="2.13.4")
    assert R.unmet_requirements(requirements, installed) == []


def test_a_missing_core_package_is_unmet() -> None:
    assert R.unmet_requirements(["pyyaml>=6.0.3"], _versions()) == [
        "pyyaml: not installed"
    ]


def test_an_extra_counts_only_when_its_package_is_installed() -> None:
    """An extra not installed (server, test) is no error; one installed in the
    wrong version is."""
    requirement = 'psycopg[binary,pool]>=3.2; extra == "server"'
    assert R.unmet_requirements([requirement], _versions()) == []
    assert R.unmet_requirements([requirement], _versions(psycopg="3.1.0")) == [
        "psycopg: 3.1.0 installed, needs >=3.2"
    ]


def test_a_requirement_for_another_platform_is_skipped() -> None:
    requirement = 'pywin32>=300; sys_platform == "nonexistent"'
    assert R.unmet_requirements([requirement], _versions()) == []


def test_an_editable_install_reads_its_checkout_not_its_stale_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The installed metadata keeps the requirements of the last sync; the
    checkout's pyproject.toml has the ones the code now needs."""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        'name = "ghsci"\n'
        'dependencies = ["gtfs-kit>=14.0.0"]\n'
        "[project.optional-dependencies]\n"
        'server = ["psycopg>=3.2"]\n'
    )
    monkeypatch.setattr(R, "_editable_source", lambda package: tmp_path)
    assert R.declared_requirements() == [
        "gtfs-kit>=14.0.0",
        'psycopg>=3.2; extra == "server"',
    ]


def test_a_regular_install_reads_its_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(R, "_editable_source", lambda package: None)
    monkeypatch.setattr(metadata, "requires", lambda package: ["duckdb==2.0.0"])
    assert R.declared_requirements() == ["duckdb==2.0.0"]


def test_the_startup_check_names_the_packages_and_the_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(R, "declared_requirements", lambda package: ["gtfs-kit>=14"])
    monkeypatch.setattr(R, "_installed_version", _versions(gtfs_kit="13.0.1"))
    with pytest.raises(RuntimeError) as raised:
        R.check_installed_requirements()
    message = str(raised.value)
    assert "gtfs-kit: 13.0.1 installed, needs >=14" in message
    assert "uv sync --locked" in message


def test_this_environment_meets_ghsci_requirements() -> None:
    """The environment the tests run in is synced: the check passes."""
    R.check_installed_requirements()
