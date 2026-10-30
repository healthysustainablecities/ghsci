"""The tile publisher's nested layer pool must not lose the project owner."""

from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest

from ghsci.principal import acting_as, current_principal
from ghsci.spatial.pmtiles import TileBuildSpec, materialize_pmtiles

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("principal", ["project-owner", None])
def test_layer_pool_binds_only_the_publishers_principal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, principal: str | None
) -> None:
    transaction: ContextVar[str | None] = ContextVar("caller_transaction", default=None)
    observed: list[tuple[str | None, str | None]] = []

    def exists(slug: str) -> bool:
        observed.append((current_principal(), transaction.get()))
        return False

    project = SimpleNamespace(
        feature=SimpleNamespace(exists_current_feature_type=exists),
        source_catalog=SimpleNamespace(list=lambda: []),
    )
    monkeypatch.setattr(
        "ghsci.spatial.pmtiles.shutil.which", lambda name: "/build/tool"
    )
    monkeypatch.setattr(
        "ghsci.spatial.pmtiles._require_pmtiles_support", lambda path: None
    )
    with acting_as(principal):
        token = transaction.set("caller-connection")
        try:
            assert (
                materialize_pmtiles(
                    project_backend=project,
                    artifact_root=tmp_path,
                    data_generation="generation",
                    specs=tuple(
                        TileBuildSpec(slug, minzoom=0, maxzoom=1)
                        for slug in ("first", "second", "third")
                    ),
                )
                == []
            )
            assert current_principal() == principal
            assert transaction.get() == "caller-connection"
        finally:
            transaction.reset(token)
    assert observed == [(principal, None)] * 3
