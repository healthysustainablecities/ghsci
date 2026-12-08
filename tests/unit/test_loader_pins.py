from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghsci.cache.sources import SourceCatalog
from ghsci.loaders.pins import SourcePinUnavailable, pinned_sources_for, step_identity
from ghsci.loaders.types import ResolvedSource
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests.unit.test_source_pins_storage import _project


def _rs(key: str, ident: str = "i") -> ResolvedSource:
    return ResolvedSource(
        source_key=key,
        provider="p",
        source_uri="u",
        identity_sha256=ident,
        resolved_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


@pytest.fixture
def catalog(tmp_path: Path):
    plane = SqliteControlPlane(tmp_path / "c.sqlite")
    cat = SourceCatalog(tmp_path / "c.sqlite")
    cat.project = _project(plane)  # type: ignore[attr-defined]
    yield cat
    cat.close()
    plane.close()


def _pin(cat: SourceCatalog, part: str, key: str, rs: ResolvedSource | None) -> None:
    cat.pin_project_source(
        project_id=cat.project,
        loader_role="gtfs",
        provider="p",
        source_key=key,
        identity_sha256=rs.identity_sha256 if rs else "x",
        source_part=part,
        resolved_json=rs.model_dump_json() if rs else None,
    )


def _call(cat, selectors, mode="use_available"):
    return pinned_sources_for(
        catalog=cat,
        project_id=cat.project,
        loader_role="gtfs",
        selectors=selectors,
        mode=mode,
    )


def test_use_available_returns_matching_pins(catalog):
    _pin(catalog, "a", "ka", _rs("ka"))
    _pin(catalog, "zz", "kz", _rs("kz"))  # not a selector part: ignored
    assert _call(catalog, {"a": "ka", "b": "kb"}) == {"a": _rs("ka")}


def test_changed_selector_drops_the_part(catalog):
    _pin(catalog, "a", "ka", _rs("ka"))
    assert _call(catalog, {"a": "other"}) == {}


def test_check_for_updates_returns_nothing(catalog):
    _pin(catalog, "a", "ka", _rs("ka"))
    assert _call(catalog, {"a": "ka"}, "check_for_updates") == {}
    assert (
        pinned_sources_for(
            catalog=None,
            project_id=catalog.project,
            loader_role="gtfs",
            selectors={"a": "ka"},
            mode="use_available",
        )
        == {}
    )


def test_pin_without_json_fails_closed(catalog):
    _pin(catalog, "a", "ka", None)
    with pytest.raises(SourcePinUnavailable) as e:
        _call(catalog, {"a": "ka"})
    assert e.value.error_code == "source_pin_unavailable"
    # named as the user knows it, as Clear downloads names it
    assert e.value.dataset == "Transit timetable a"


def test_single_part_identity_is_unchanged():
    assert step_identity({"": _rs("k", "abc")}) == "abc"


def test_parts_identity_is_order_independent():
    a, b = _rs("a", "1"), _rs("b", "2")
    assert step_identity({"a": a, "b": b}) == step_identity({"b": b, "a": a})
    assert step_identity({"a": a, "b": b}) != step_identity({"a": b, "b": a})


def test_corrupt_pin_json_fails_closed(catalog):
    catalog.pin_project_source(
        project_id=catalog.project,
        loader_role="gtfs",
        provider="p",
        source_key="ka",
        identity_sha256="x",
        source_part="a",
        resolved_json='{"source_key": 1}',
    )
    with pytest.raises(SourcePinUnavailable) as e:
        _call(catalog, {"a": "ka"})
    assert e.value.error_code == "source_pin_unavailable"
    assert e.value.dataset == "Transit timetable a"
    assert isinstance(e.value.__cause__, ValidationError)
