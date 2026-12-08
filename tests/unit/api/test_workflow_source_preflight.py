from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from ghsci.api.workflow_service import _sources_changed
from ghsci.loaders.builtins.gtfs import GtfsLoader
from ghsci.loaders.builtins.osm import OsmLoader
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
from ghsci.loaders.types import ResolvedSource
from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin

pytestmark = pytest.mark.unit


def _source(identity: str) -> ResolvedSource:
    return ResolvedSource(
        source_key="selector",
        provider="osm_extract",
        source_uri="https://example.test/extract.osm.pbf",
        identity_sha256=identity,
        validator_value="validator",
        resolved_at=datetime.now(UTC),
        metadata={
            "extract_id": "extract",
            "extract_source": "any",
            "aoi_bbox": [-1.0, 1.0, -1.0, 1.0],
        },
    )


def _pin(role: str, identity: str = "old") -> ProjectSourcePin:
    return ProjectSourcePin(
        project_id="project",
        loader_role=role,
        provider="osm_extract",
        source_key="selector",
        identity_sha256=identity,
        selected_at=datetime.now(UTC),
        resolved_json=_source(identity).model_dump_json(),
    )


class _Catalog:
    def __init__(self, pins: dict[str, list[ProjectSourcePin]]) -> None:
        self.pins = pins

    def list_project_sources(
        self, project_id: str, role: str
    ) -> list[ProjectSourcePin]:
        return self.pins.get(role, [])


def _probe(pins: dict[str, list[ProjectSourcePin]]) -> bool | None:
    plane = SimpleNamespace(
        cache_catalog=_Catalog(pins), path="/tmp/test-control.sqlite"
    )
    deployment = SimpleNamespace(cache=SimpleNamespace(enabled=True))
    return _sources_changed(
        project_id="project",
        plane=plane,
        deployment=deployment,
        loader_classes=[OsmLoader, GtfsLoader, UrbanHeatLoader],
    )


@pytest.mark.parametrize(
    ("resolved_identity", "changed"), [("old", False), ("new", True)]
)
def test_osm_compares_the_remote_with_its_project_pin(
    monkeypatch: pytest.MonkeyPatch, resolved_identity: str, changed: bool
) -> None:
    seen: list[dict[str, Any]] = []

    def resolve(params: dict[str, Any], **kwargs: Any) -> dict[str, ResolvedSource]:
        seen.append(params | kwargs)
        return {"": _source(resolved_identity)}

    monkeypatch.setattr(OsmLoader, "resolve_source_with_context", resolve)
    assert _probe({"osm": [_pin("osm")]}) is changed
    # read from the pin itself, as an update check would resolve it
    assert seen[0]["aoi_bbox"] == [-1.0, 1.0, -1.0, 1.0]
    assert seen[0]["source_update_mode"] == "check_for_updates"
    assert seen[0]["pinned"] == {}


def test_an_operator_file_has_nothing_to_probe() -> None:
    pin = _pin("osm")
    operator = ProjectSourcePin(**{**pin.__dict__, "provider": "operator"})
    assert _probe({"osm": [operator]}) is None


def test_freshness_probe_asks_every_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any source that changed is an update; all unknown is unknown."""
    answers: dict[str, bool | None] = {}

    def osm(pin: ProjectSourcePin, **_: Any) -> bool | None:
        return answers["osm"]

    def gtfs(pin: ProjectSourcePin, **_: Any) -> bool | None:
        return answers[pin.source_part]

    monkeypatch.setattr(OsmLoader, "source_changed", osm)
    monkeypatch.setattr(GtfsLoader, "source_changed", gtfs, raising=False)
    pins = {
        "osm": [_pin("osm")],
        "gtfs": [
            ProjectSourcePin(**{**_pin("gtfs").__dict__, "source_part": "feed-a"}),
            ProjectSourcePin(**{**_pin("gtfs").__dict__, "source_part": "feed-b"}),
        ],
    }
    answers.update({"osm": None, "feed-a": None, "feed-b": None})
    assert _probe(pins) is None
    # one source that cannot tell is enough to need the update run
    answers.update({"osm": False})
    assert _probe(pins) is None
    answers.update({"feed-a": False, "feed-b": False})
    assert _probe(pins) is False
    answers.update({"feed-b": True})
    assert _probe(pins) is True
    # no pin at all: nothing could answer
    assert _probe({}) is None


def test_a_pinned_source_without_a_check_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OSM unchanged and a pinned urban heat (no ``source_changed``): the update
    check must run, not answer "nothing to do"."""
    monkeypatch.setattr(OsmLoader, "source_changed", lambda pin, **_: False)
    assert _probe({"osm": [_pin("osm")]}) is False
    both = {"osm": [_pin("osm")], "urban_heat": [_pin("urban_heat")]}
    assert _probe(both) is None
