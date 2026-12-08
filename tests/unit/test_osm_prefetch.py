"""OSM source prefetch lands the exact artifact ``fetch_raw`` will look for.

The whole point of ``_land_osm_extract`` being shared is one cache-key
discipline: a prefetch and a later loader fetch of the same extract resolve
to the same landing, so the second flight is a hit, not a second download.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import ghsci.loaders.builtins.osm as osm_module
from ghsci.loaders.builtins.osm import OsmLoader, _land_osm_extract
from ghsci.loaders.types import ResolvedSource

pytestmark = pytest.mark.unit

_PAYLOAD = b"fake-pbf-bytes"


def _resolved(
    url: str = "https://x/nord-ovest-latest.osm.pbf",
    *,
    content_sha256: str | None = None,
) -> ResolvedSource:
    return ResolvedSource(
        source_key="osm:test",
        provider="osm_extract",
        source_uri=url,
        identity_sha256="ident",
        validator_kind="md5",
        validator_value=hashlib.md5(_PAYLOAD).hexdigest(),  # noqa: S324
        content_sha256=content_sha256,
        resolved_at=datetime.now(UTC),
        metadata={"extract_id": "geofabrik:nord-ovest"},
    )


class _FakeStream:
    """Minimal stand-in for ``httpx.stream``'s context manager."""

    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, calls: list[str], url: str, **_kwargs: Any) -> None:
        calls.append(url)

    def __enter__(self) -> _FakeStream:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self, _size: int) -> Any:
        yield _PAYLOAD


def test_land_osm_extract_second_flight_is_a_cache_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        "httpx.stream",
        lambda method, url, **kwargs: _FakeStream(calls, url),
    )
    resolved = _resolved()

    first, name_1 = _land_osm_extract(
        resolved,
        fetch_timeout_seconds=5.0,
        base_dir=tmp_path / "osm",
        cache_enabled=True,
        cache_catalog_path=None,
        force=False,
    )
    second, name_2 = _land_osm_extract(
        resolved,
        fetch_timeout_seconds=5.0,
        base_dir=tmp_path / "osm",
        cache_enabled=True,
        cache_catalog_path=None,
        force=False,
    )

    assert calls == [resolved.source_uri], "second land re-downloaded"
    assert name_1 == name_2 == "nord-ovest-latest.osm.pbf"
    assert first.root_path == second.root_path
    assert second.outcome == "hit"
    assert (second.root_path / name_2).read_bytes() == _PAYLOAD


def test_prefetch_source_skips_without_durable_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        osm_module,
        "_land_osm_extract",
        lambda *a, **k: pytest.fail("must not land into scratch"),
    )
    OsmLoader.prefetch_source(
        {"aoi_bbox": (7.0, 45.0, 8.0, 45.5)},
        {},
        cache_dir=None,
        cache_catalog_path=None,
        cache_enabled=True,
        pinned={},
    )
    OsmLoader.prefetch_source(
        {"aoi_bbox": (7.0, 45.0, 8.0, 45.5)},
        {},
        cache_dir=Path("/tmp/x"),
        cache_catalog_path=None,
        cache_enabled=False,
        pinned={},
    )


def test_prefetch_source_skips_operator_uploads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        osm_module,
        "_land_osm_extract",
        lambda *a, **k: pytest.fail("uploads have nothing to prefetch"),
    )
    OsmLoader.prefetch_source(
        {"source_path": str(tmp_path / "local.osm.pbf")},
        {},
        cache_dir=tmp_path / "cache",
        cache_catalog_path=None,
        cache_enabled=True,
        pinned={},
    )


def test_prefetch_source_lands_resolved_extract_under_cache_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved = _resolved()
    landed: list[dict[str, Any]] = []

    def fake_resolve(params: dict[str, Any], **_kwargs: Any) -> ResolvedSource:
        assert params.get("aoi_bbox") is not None
        return resolved

    def fake_land(res: ResolvedSource, **kwargs: Any) -> tuple[Any, str]:
        landed.append({"resolved": res, **kwargs})
        return object(), "nord-ovest-latest.osm.pbf"

    monkeypatch.setattr(
        OsmLoader,
        "resolve_source_with_context",
        classmethod(lambda cls, params, **kwargs: {"": fake_resolve(params, **kwargs)}),
    )
    monkeypatch.setattr(osm_module, "_land_osm_extract", fake_land)

    OsmLoader.prefetch_source(
        {"aoi_bbox": (7.0, 45.0, 8.0, 45.5)},
        {},
        cache_dir=tmp_path / "cache",
        cache_catalog_path=tmp_path / "catalog.sqlite",
        cache_enabled=True,
        pinned={},
    )

    assert len(landed) == 1
    assert landed[0]["resolved"] is resolved
    assert landed[0]["base_dir"] == tmp_path / "cache" / "osm"
    assert landed[0]["cache_catalog_path"] == tmp_path / "catalog.sqlite"


def test_prefetch_leaves_a_pinned_extract_that_left_the_cache_to_the_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project pinned to an extract the cache has since evicted reruns from
    its clipped copy, which only the loader can see. Downloading here would
    fetch the provider's newer file and fail the run ahead of it."""
    landed: list[str] = []
    calls: list[str] = []
    resolved = _resolved(content_sha256=hashlib.sha256(_PAYLOAD).hexdigest())
    monkeypatch.setattr(
        OsmLoader,
        "resolve_source_with_context",
        classmethod(lambda cls, params, **kwargs: {"": resolved}),
    )
    monkeypatch.setattr(
        "httpx.stream", lambda method, url, **kwargs: _FakeStream(calls, url)
    )
    real_land = osm_module._land_osm_extract

    def recording_land(res: ResolvedSource, **kwargs: Any) -> tuple[Any, str]:
        landed.append(res.source_uri)
        return real_land(res, **kwargs)

    monkeypatch.setattr(osm_module, "_land_osm_extract", recording_land)
    prefetch = {
        "params": {"aoi_bbox": (7.0, 45.0, 8.0, 45.5)},
        "upstreams": {},
        "cache_dir": tmp_path / "cache",
        "cache_catalog_path": tmp_path / "global.sqlite",
        "cache_enabled": True,
        "pinned": {},
    }

    OsmLoader.prefetch_source(**prefetch)  # type: ignore[arg-type]
    assert landed == [] and calls == []

    # While the pinned extract is still cached, prefetch lands it as before:
    # a hit, so nothing is downloaded either.
    _land_osm_extract(
        _resolved(),
        fetch_timeout_seconds=5.0,
        base_dir=tmp_path / "cache" / "osm",
        cache_enabled=True,
        cache_catalog_path=tmp_path / "global.sqlite",
    )
    assert calls == [resolved.source_uri]
    OsmLoader.prefetch_source(**prefetch)  # type: ignore[arg-type]
    assert landed == [resolved.source_uri]
    assert calls == [resolved.source_uri]


def test_a_region_without_bounds_skips_the_download_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No bbox means no extract to choose: the step is skipped, as before pins,
    and no pin is looked up for a selector that cannot be built."""
    from types import SimpleNamespace
    from uuid import uuid4

    from ghsci.orchestration import orchestrator as orchestrator_module
    from ghsci.orchestration.orchestrator import Orchestrator
    from ghsci.storage.ids import RunId, TaskId

    completed: list[str] = []

    def complete_task(tid: Any, status: str, **_kw: Any) -> Any:
        completed.append(status)
        return SimpleNamespace(node_ref=str(tid))

    monkeypatch.setattr(
        osm_module,
        "_land_osm_extract",
        lambda *a, **k: pytest.fail("nothing to download without a bbox"),
    )
    monkeypatch.setattr(
        orchestrator_module,
        "pinned_sources_for",
        lambda **_k: pytest.fail("no selector, so no pin to look up"),
    )
    orchestrator = Orchestrator(
        global_backend=SimpleNamespace(  # type: ignore[arg-type]
            task=SimpleNamespace(
                transition_ready=lambda _ids: None,
                mark_task_running=lambda _tid, **_kw: None,
                complete_task=complete_task,
            )
        ),
        project_backend=object(),  # type: ignore[arg-type]
        project_id=uuid4(),  # type: ignore[arg-type]
        config_snapshot_id=uuid4(),  # type: ignore[arg-type]
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
        cache_dir=tmp_path / "cache",
        cache_catalog_path=tmp_path / "global.sqlite",
        cache_enabled=True,
    )

    outcome = orchestrator._run_download(  # noqa: SLF001
        RunId(uuid4()), OsmLoader, TaskId(uuid4()), {}, {}
    )

    assert outcome == "succeeded"
    assert completed == ["succeeded"]
