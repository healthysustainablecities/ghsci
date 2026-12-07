from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ghsci.api.workflow_service import _remote_osm_source_changed
from ghsci.loaders.builtins.osm import OsmLoader
from ghsci.loaders.types import ResolvedSource

pytestmark = pytest.mark.unit


class _Catalog:
    def __init__(self, identity: str) -> None:
        self.pin = SimpleNamespace(
            provider="osm_extract", source_key="selector", identity_sha256=identity
        )
        self.source = SimpleNamespace(
            metadata={"aoi_bbox": [-1.0, 1.0, -1.0, 1.0], "extract_source": "any"}
        )

    def get_project_source(self, project_id: str, role: str):
        return self.pin

    def get_source(self, provider: str, source_key: str):
        return self.source


@pytest.mark.parametrize(
    ("resolved_identity", "changed"), [("old", False), ("new", True)]
)
def test_remote_osm_preflight_compares_against_successful_project_pin(
    monkeypatch: pytest.MonkeyPatch, resolved_identity: str, changed: bool
) -> None:
    def resolve(params, **kwargs):
        return {
            "": ResolvedSource(
                source_key="selector",
                provider="osm_extract",
                source_uri="https://example.test/extract.osm.pbf",
                identity_sha256=resolved_identity,
                validator_value="validator",
                resolved_at=datetime.now(UTC),
                metadata={"extract_id": "extract"},
            )
        }

    monkeypatch.setattr(OsmLoader, "resolve_source_with_context", resolve)
    plane = SimpleNamespace(
        cache_catalog=_Catalog("old"), path="/tmp/test-control.sqlite"
    )
    deployment = SimpleNamespace(cache=SimpleNamespace(enabled=True))

    assert (
        _remote_osm_source_changed(
            project_id="project", plane=plane, deployment=deployment
        )
        is changed
    )
