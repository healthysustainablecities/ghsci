"""Tier 2 — the documentation app releases the stores it opened."""

from __future__ import annotations

import gc
from pathlib import Path

import pytest

from ghsci.api.docs_app import build_documentation_app
from ghsci.storage.interfaces.identity import AuthStoreUnavailableError

pytestmark = pytest.mark.unit


def test_its_stores_are_closed_once_the_app_is_gone(tmp_path: Path) -> None:
    """Nothing serves this app for long and most callers only read its schema,
    so its stores close with the app rather than on a shutdown nobody runs."""

    app = build_documentation_app(tmp_path)
    connection = app.state.control_plane._con  # noqa: SLF001
    store = app.state.auth_runtime.store
    del app
    gc.collect()

    with pytest.raises(Exception, match="closed database"):
        connection.execute("SELECT 1")
    with pytest.raises(AuthStoreUnavailableError), store.repository():
        pass
