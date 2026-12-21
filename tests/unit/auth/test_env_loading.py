"""Tier 2 — the operator CLIs must see the deployment's ``.env``.

``DeploymentConfig`` reads environment variables only, and deliberately so: a
settings class that auto-read a file from the working directory would let a
developer's ``.env`` leak into every test run. The server never needed one —
``make dev`` sources it, systemd uses ``EnvironmentFile=`` — but the CLIs had
neither, so ``python -m ghsci.auth.activate`` on a production box read
defaults and would validate a deployment that does not exist.

Four properties, each of which was wrong or would have gone wrong:

1. ``GHSCI_``-prefixed values reach ``DeploymentConfig``;
2. everything else is ignored — a real ``.env`` here carries ``PORT`` and
   ``ORIGIN`` from the retired Node adapter, and ``DeploymentConfig`` forbids
   extras, so passing them through turns a working box into a startup error;
3. the real environment wins, matching ``EnvironmentFile=`` — a value exported
   for this invocation was set on purpose;
4. an explicitly named file that is missing raises, while a missing *default*
   is fine (configuring purely through the environment is legitimate).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from ghsci.auth.env import default_env_paths, load_cli_context, load_env_file
from ghsci.settings import DeploymentConfig

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_env() -> Iterator[None]:
    """Restore every GHSCI variable, including ones loaded outside monkeypatch.

    ``load_env_file`` necessarily writes directly to ``os.environ``.  Merely
    deleting variables with ``monkeypatch`` at setup does not track variables
    the loader creates later, so those additions used to survive teardown and
    reconfigure the next test in the process.
    """

    original = {
        name: value for name, value in os.environ.items() if name.startswith("GHSCI_")
    }
    for name in list(os.environ):
        if name.startswith("GHSCI_"):
            os.environ.pop(name)
    try:
        yield
    finally:
        for name in list(os.environ):
            if name.startswith("GHSCI_"):
                os.environ.pop(name)
        os.environ.update(original)


def _env_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(body)
    return path


def test_only_prefixed_values_reach_the_deployment(tmp_path: Path) -> None:
    """``DeploymentConfig`` has ``extra="forbid"``, so exporting a stray
    ``PORT`` makes it refuse to construct — the CLI would die reading a file it
    was meant to read."""

    path = _env_file(
        tmp_path,
        "PORT=3000\nORIGIN=http://x\n"
        "GHSCI_AUTH__MODE=bootstrap\nGHSCI_AUTH__SENTINEL_PATH=/srv/marker\n",
    )

    assert load_env_file(path) == path

    assert "PORT" not in os.environ
    assert "ORIGIN" not in os.environ
    deployment = DeploymentConfig()
    assert deployment.auth.mode == "bootstrap"
    assert str(deployment.auth.sentinel_path) == "/srv/marker"


def test_the_real_environment_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same precedence as systemd's ``EnvironmentFile=``: a value exported for
    this invocation beats the file, so an operator can override for one run."""

    monkeypatch.setenv("GHSCI_AUTH__MODE", "enforced")
    path = _env_file(tmp_path, "GHSCI_AUTH__MODE=disabled\n")

    load_env_file(path)

    assert os.environ["GHSCI_AUTH__MODE"] == "enforced"


def test_a_named_file_that_is_missing_raises(tmp_path: Path) -> None:
    """An operator who passes ``--env-file`` is entitled to be told it is not
    there, rather than silently getting defaults — which is precisely how a
    cutover validates the wrong deployment and reports success."""

    with pytest.raises(FileNotFoundError):
        load_env_file(tmp_path / "nope.env")


def test_the_install_root_is_searched_before_the_working_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operator runs these from wherever they are standing; the deployed
    ``.env`` lives at the install root, and a stray file in ``$PWD`` must not
    quietly win over it."""

    monkeypatch.setenv("GHSCI_APP_DIR", "/opt/somewhere")

    assert default_env_paths() == [Path("/opt/somewhere/.env"), Path(".env")]


def test_quoted_values_survive(tmp_path: Path) -> None:
    """Parsed by pydantic-settings' own reader rather than a hand-rolled
    splitter — a secret mangled by naive quote handling fails at verification
    time with no clue why."""

    path = _env_file(tmp_path, 'GHSCI_AUTH__SECRET_KEY="a b#c"\n')

    load_env_file(path)

    assert os.environ["GHSCI_AUTH__SECRET_KEY"] == "a b#c"


def test_the_cli_loader_leaves_the_environment_as_it_found_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The regression that broke a whole test session.

    ``main()`` is called in-process by the end-to-end tests, so a CLI that
    exported the repository's own ``.env`` reconfigured every test that ran
    after it — ``GHSCI_AUTH__MODE=enforced`` leaking out of ``bootstrap`` made
    fifty unrelated fixtures fail at app construction, with nothing in their
    own source to explain it. The file must apply only long enough to build
    the settings object.
    """

    # Both inputs to the resolution are pinned, because the ASSERTION is about
    # what the loader resolves — and `load_env_file` is documented
    # environment-wins, over `[GHSCI_APP_DIR/.env, ./.env]` with GHSCI_APP_DIR
    # defaulting to /opt/ghsci. Left ambient, this test reads whatever the host
    # happens to be: on a machine that IS a GHSCI deployment it resolved
    # production's `enforced` and failed, which is a true statement about that
    # box and says nothing about the loader. Pinning them is not the test
    # avoiding reality; the environment-wins rule has its own test above.
    monkeypatch.delenv("GHSCI_AUTH__MODE", raising=False)
    monkeypatch.setenv("GHSCI_APP_DIR", str(tmp_path / "app"))
    monkeypatch.chdir(tmp_path)
    _env_file(tmp_path, "GHSCI_AUTH__MODE=bootstrap\n")
    before = dict(os.environ)

    context = load_cli_context()

    assert context.deployment.auth.mode == "bootstrap"
    assert context.env_file == Path(".env")
    assert dict(os.environ) == before


def test_the_cli_loader_reports_when_there_was_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GHSCI_APP_DIR", str(tmp_path / "absent"))

    context = load_cli_context()

    assert context.env_file is None
    assert "environment only" in context.describe()


def test_the_cli_loader_registers_the_edition_s_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server-edition box stores in Postgres, whose adapter only exists once the
    edition registers it. The API and the apply worker load the edition; the
    CLIs did not, so ``bootstrap --adopt-unowned`` on production stopped at
    "unknown storage backend 'postgres'" before doing anything."""

    from ghsci.storage import manager

    # Unregistered for this test, whatever an earlier test in the process loaded.
    monkeypatch.setattr(manager, "_BACKEND_FACTORIES", {"duckdb": manager._open_duckdb})
    path = _env_file(tmp_path, "GHSCI_EDITION=server\n")

    context = load_cli_context(path)

    assert context.deployment.storage.backend == "postgres"
    assert "postgres" in manager.registered_backends()
