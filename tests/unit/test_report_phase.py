"""Tier 2 — the report phase: one PDF per language from the published snapshot,
each a task, a ``report_run`` and a ``report`` file asset; imagery frozen once
beside the PDFs; an unchanged report not rendered again; a failed language
failing the phase with an incident. The snapshot is the small one
``test_report_build`` writes; the workflow and project stores are fakes that
record what the phase writes."""

from __future__ import annotations

import json
import shutil
import threading
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.diagnostics import FailureEnvelopeFactory
from ghsci.indicators.methodology import methodology_identity, resolve_methodology
from ghsci.redaction import Redactor
from ghsci.reports import phase as P
from ghsci.reports.build import MAPS, _bundled_only
from ghsci.reports.context import ReportBasemap
from ghsci.reports.render import RenderFailed
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.deployment import COPERNICUS_SENTINEL2, ReportingSettings
from ghsci.settings.examples import las_palmas_template
from ghsci.spatial.snapshots import result_name
from ghsci.storage.errors import GridLayerUnavailable
from tests.unit.test_report_build import (
    GENERATION,
    REGION_VALUES,
    RESULT_SET,
    write_snapshot,
)

pytestmark = pytest.mark.unit


class _Tasks:
    def __init__(self) -> None:
        self.rows: dict[Any, SimpleNamespace] = {}

    def list_for_run(self, run_id: Any) -> list[SimpleNamespace]:
        return list(self.rows.values())

    def bulk_insert_tasks(self, tasks: list[Any]) -> None:
        for t in tasks:
            self.rows[t.id] = SimpleNamespace(
                id=t.id, node_ref=t.node_ref, status="pending"
            )

    def transition_ready(self, ids: list[Any]) -> None:
        pass

    def mark_task_running(self, tid: Any, *, started_at: datetime) -> None:
        self.rows[tid].status = "running"

    def complete_task(
        self, tid: Any, *, status: str, completed_at: datetime, **_: Any
    ) -> None:
        self.rows[tid].status = status


class _Runs:
    def __init__(self) -> None:
        self.status = "pending"
        self.error: str | None = None

    def get(self, run_id: Any) -> Any:
        return self

    def mark_run_running(self, run_id: Any, *, started_at: datetime) -> None:
        self.status = "running"

    def complete_run(
        self,
        run_id: Any,
        *,
        status: str,
        completed_at: datetime,
        error: str | None = None,
    ) -> None:
        self.status, self.error = status, error


class _Progress:
    def __init__(self) -> None:
        self.task, self.run = _Tasks(), _Runs()
        self.incidents: list[Any] = []

    def complete_run_with_incident(
        self, run_id: Any, *, failure: Any, status: str, **kw: Any
    ) -> None:
        self.incidents.append(failure)
        self.run.complete_run(run_id, status=status, completed_at=datetime.now(UTC))

    def complete_task_with_incident(
        self, tid: Any, *, failure: Any, status: str, **kw: Any
    ) -> None:
        self.incidents.append(failure)
        self.task.rows[tid].status = status


class _ProjectBackend:
    """The project store as the phase reads it: the results it prints (stamped
    with their methodology and software), the sources and the generation's
    ingestion runs ("About these figures"), and what it records."""

    def __init__(self) -> None:
        self.runs: dict[str, Any] = {}
        self.assets: list[dict[str, Any]] = []
        self.report_run = SimpleNamespace(
            ensure_definition=lambda slug, name, languages: None,
            record_run=lambda run: self.runs.__setitem__(run.id, run),
        )
        self.file_asset = SimpleNamespace(register_file_asset=self._register)
        published = datetime(2026, 10, 9, 8, tzinfo=UTC)
        self.indicator_result = SimpleNamespace(
            current_succeeded_sets_by_slug=lambda **_: {},
            get_result_set=lambda i: SimpleNamespace(
                created_at=published,
                completed_at=published,
                code_version="215febb/0.1.0",
                parameters_json={"methodology": "legacy_v4_16"},
                lineage_json={
                    "methodology": methodology_identity(
                        resolve_methodology("legacy_v4_16")
                    )
                },
            ),
        )
        sources = {
            role: SimpleNamespace(id=uuid4(), integration_role=role, slot_name=role)
            for role in ("osm", "population", "gtfs")
        }
        self.source_catalog = SimpleNamespace(list=lambda: list(sources.values()))
        self.observation = SimpleNamespace(list_current_observations=lambda **_: [])
        self.feature = SimpleNamespace(list_current_features=lambda **_: [])
        runs = {
            "osm": {},
            "population": {
                "population_source": {
                    "dataset_id": "ghsl_ghs_pop_r2023a",
                    "certified": True,
                    "fetch": {"provider": "ghsl", "year": 2025, "release": "R2023A"},
                }
            },
            "gtfs": {},
        }
        generation = [
            SimpleNamespace(
                id=uuid4(),
                source_id=sources[role].id,
                status="succeeded",
                details_json=details,
                parameters_json=(
                    {
                        "feature_type_id": str(uuid4()),
                        "feed_paths": ["guaguas.zip"],
                        "time_window": {"start": "07:00:00", "end": "19:00:00"},
                    }
                    if role == "gtfs"
                    else {}
                ),
            )
            for role, details in runs.items()
        ]
        self.ingestion_run = SimpleNamespace(
            # a later data preparation that reused every loader lists the
            # same runs (``_LATER``)
            list_by_phase_run=lambda phase: (
                generation if str(phase) in (GENERATION, _LATER) else []
            ),
            list_by_source=lambda source, status: [],
        )
        osm_run = generation[0].id
        self.loader_manifest = SimpleNamespace(
            get_manifest=lambda run_id: (
                SimpleNamespace(
                    standardized_asset_json={
                        "metadata_json": {
                            "prepared_osm": {
                                "source_replication_timestamp": "2026-10-01T20:21:02Z"
                            }
                        }
                    }
                )
                if run_id == str(osm_run)
                else None
            )
        )

    def _register(self, **row: Any) -> Any:
        self.assets.append(row)
        return SimpleNamespace(id=uuid4())


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An artifact root holding a published snapshot; the phase's own rewrite
    of it is recorded, not run (it reads the project database)."""
    import ghsci.spatial.snapshots as snapshots

    monkeypatch.setattr(
        snapshots,
        "materialize_generation_snapshots",
        lambda **kw: _materialized.append(kw["phase"]),
    )
    _materialized.clear()
    return write_snapshot(tmp_path / "artifacts", REGION_VALUES)


_materialized: list[str] = []


def _phase(
    root: Path,
    *,
    languages: tuple[str, ...] = ("en",),
    templates: tuple[str, ...] = ("spatial",),
    settings: ReportingSettings | None = None,
    is_cancelled: Any = lambda: False,
    forget_cancellation: Any = lambda: None,
    backend: _ProjectBackend | None = None,
    generation: str = GENERATION,
) -> tuple[P.ReportPhase, _Progress, _ProjectBackend, list[str]]:
    project = las_palmas_template()
    reporting = project.reporting.model_copy(
        update={
            "languages": {k: project.reporting.languages[k] for k in languages},
            "templates": list(templates),
        }
    )
    progress, backend = _Progress(), backend or _ProjectBackend()
    lineage: list[str] = []
    runner = P.ReportPhase(
        progress=progress,
        project_backend=backend,
        project=project.model_copy(update={"reporting": reporting}),
        phase_run_id=str(uuid4()),
        config_snapshot_id=str(uuid4()),
        data_generation=generation,
        artifact_root=root,
        settings=settings,
        local_paths=lambda: nullcontext(_bundled_only),
        is_cancelled=is_cancelled,
        forget_cancellation=forget_cancellation,
        envelopes=FailureEnvelopeFactory(
            redactor=Redactor(root), runtime_manifest=dict
        ),
        lineage=lineage.append,
    )
    runner.prepare()
    return runner, progress, backend, lineage


@pytest.mark.parametrize("slug", [*list(MAPS.values())[:1], "not_in_the_report"])
def test_a_result_the_report_needs_and_cannot_read_is_named(
    root: Path, slug: str
) -> None:
    """The snapshot left a result of the grid out: no map is drawn without it."""
    path = root / "snapshots" / GENERATION / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["files"]["indicator_results.parquet"]["missing_layers"] = [
        result_name(slug, las_palmas_template().street_network.profile)
    ]
    path.write_text(json.dumps(manifest))

    runner, progress, backend, _ = _phase(root)
    runner.dispatch()

    if slug == "not_in_the_report":
        assert progress.run.status == "succeeded"
        return
    assert progress.run.status == "failed" and backend.runs == {}
    [incident] = progress.incidents
    assert slug in str(incident)


@pytest.mark.parametrize("lst_computed", [True, False])
def test_lst_map_missing_when_layer_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lst_computed: bool
) -> None:
    """The snapshot left the temperature layer out: the report does not drop its map,
    unless the project did not compute the temperature, so the report has none."""
    import ghsci.spatial.snapshots as snapshots

    monkeypatch.setattr(snapshots, "materialize_generation_snapshots", lambda **_: None)
    values = {"pop_urban_heat_land_surface_temp_c": 36.4} if lst_computed else {}
    root = write_snapshot(tmp_path / "artifacts", REGION_VALUES | values)
    path = root / "snapshots" / GENERATION / "manifest.json"
    manifest = json.loads(path.read_text())
    left_out = manifest["files"]["observations.parquet"]
    left_out["missing_layers"] = ["ndbi"]  # one the report does not draw
    path.write_text(json.dumps(manifest))
    _phase(root)[0]._context()

    left_out["missing_layers"] = ["lst_c", "ndbi"]
    path.write_text(json.dumps(manifest))
    if not lst_computed:
        assert "land_surface_temperature" not in _phase(root)[0]._context()[0].maps
        return
    with pytest.raises(GridLayerUnavailable, match="lst_c") as refused:
        _phase(root)[0]._context()
    assert refused.value.context == {
        "indicator_slugs": [],
        "attribute_keys": ["lst_c"],
    }


def test_each_language_is_rendered_recorded_and_registered(root: Path) -> None:
    runner, progress, backend, lineage = _phase(root, languages=("en", "es"))
    runner.dispatch()

    assert _materialized == ["geometry", "results"]
    assert progress.run.status == "succeeded" and lineage == ["START", "succeeded"]
    assert {t.node_ref: t.status for t in progress.task.rows.values()} == {
        "report.spatial.en": "succeeded",
        "report.spatial.es": "succeeded",
    }
    pdfs = sorted(P.reports_dir(root, GENERATION).glob("*.pdf"))
    assert [p.name.split(".")[:2] for p in pdfs] == [
        ["spatial", "en"],
        ["spatial", "es"],
    ]
    assert all(p.read_bytes().startswith(b"%PDF-") for p in pdfs)
    assert sorted(a["metadata_json"]["language"] for a in backend.assets) == [
        "en",
        "es",
    ]
    assert all(a["zone"] == "report" for a in backend.assets)
    runs = list(backend.runs.values())
    assert [r.status for r in runs] == ["succeeded", "succeeded"]
    assert all(r.indicator_result_set_ids == [RESULT_SET] for r in runs)
    assert {r.output_asset_id for r in runs} and None not in {
        r.output_asset_id for r in runs
    }


def test_an_unchanged_report_is_not_rendered_again(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _phase(root)[0].dispatch()
    rendered = list(P.reports_dir(root, GENERATION).glob("*.pdf"))
    # every run rewrites the snapshot, dating its manifest anew
    manifest = root / "snapshots" / GENERATION / "manifest.json"
    manifest.write_text(
        json.dumps(
            json.loads(manifest.read_text()) | {"created_at": "2026-10-11T09:00:00Z"}
        )
    )

    def refuse(*a: Any, **kw: Any) -> None:
        raise AssertionError("rendered again")

    monkeypatch.setattr("ghsci.reports.render.render_in_subprocess", refuse)
    runner, progress, backend, _ = _phase(root)
    runner.dispatch()

    assert progress.run.status == "succeeded"
    assert list(P.reports_dir(root, GENERATION).glob("*.pdf")) == rendered
    assert backend.assets[0]["storage_uri"] == rendered[0].resolve().as_uri()


def test_imagery_is_frozen_once_beside_the_reports(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.reports.basemap as basemap

    fetched: list[tuple[bool, str | None]] = []

    def freeze(
        source: Any, extent: Any, crs: str, *, greyscale: bool, day: Any, **kw: Any
    ) -> Any:
        fetched.append((greyscale, day))
        credit = "Contains modified Copernicus Sentinel data 2026"
        return ReportBasemap(jpeg=b"\xff\xd8\xff frozen", attribution=credit), {
            "properties": {"datetime": "2026-06-12T11:52:29Z", "attribution": credit},
            "assets": {"image": {"href": ""}},
        }

    monkeypatch.setattr(basemap, "freeze", freeze)
    monkeypatch.setattr(basemap, "clear_day", lambda *a, **kw: "2026-06-12")
    settings = ReportingSettings(basemap=COPERNICUS_SENTINEL2)
    runner, progress, _, _ = _phase(root, settings=settings)
    runner._render = lambda *a: True  # type: ignore[method-assign]  # imagery only
    runner.dispatch()

    # the maps share one window: one greyscale image, and the study region's
    # colour one, drawn from the day the first one was
    assert sorted(g for g, _ in fetched) == [False, True]
    assert [day for _, day in fetched] == ["2026-06-12", "2026-06-12"]
    frozen = sorted(p.name for p in P.reports_dir(root, GENERATION).iterdir())
    assert len(frozen) == 4 and all(n.startswith("basemap-") for n in frozen)

    fetched.clear()
    runner, _, _, _ = _phase(root, settings=settings)
    drawn: list[Any] = []
    runner._render = lambda context, *a: drawn.append(context) or True  # type: ignore[method-assign]
    runner.dispatch()
    assert fetched == []  # read back, not fetched again
    [context] = drawn
    basemaps = [m.basemap for m in (*context.maps.values(), context.study_region)]
    assert {b.attribution for b in basemaps} == {
        "Contains modified Copernicus Sentinel data 2026"  # the frozen file's credit
    }


def _window(west: float) -> tuple[tuple[float, float, float, float], bool]:
    return (west, 0.0, west + 10.0, 10.0), True


def test_the_day_is_picked_first_and_every_window_is_fetched_together(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.reports.basemap as basemap

    together = threading.Barrier(4, timeout=10)  # breaks if they take turns
    days: dict[float, str | None] = {}
    picked: list[float] = []

    def clear_day(source: Any, extent: Any, crs: str, **kw: Any) -> str:
        picked.append(extent[0])
        return "2026-06-12"

    def freeze(source: Any, extent: Any, crs: str, *, day: Any, **kw: Any) -> Any:
        days[extent[0]] = day
        together.wait()
        return ReportBasemap(jpeg=b"%d" % extent[0], attribution="credit"), {
            "properties": {"datetime": "2026-06-12T11:52:29Z", "attribution": "credit"},
            "assets": {"image": {"href": ""}},
        }

    monkeypatch.setattr(basemap, "freeze", freeze)
    monkeypatch.setattr(basemap, "clear_day", clear_day)
    runner = _phase(root, settings=ReportingSettings(basemap=COPERNICUS_SENTINEL2))[0]
    windows = [_window(w) for w in (1.0, 2.0, 1.0, 3.0, 4.0)]
    frozen = runner._imagery(windows, "EPSG:5635")

    assert picked == [1.0]  # over the first window, once
    assert days == dict.fromkeys((1.0, 2.0, 3.0, 4.0), "2026-06-12")
    # each window its own picture, in the order asked; a repeated one fetched once
    assert [b.jpeg for b in frozen if b] == [b"1", b"2", b"1", b"3", b"4"]


def test_a_source_that_is_down_is_tried_once_beside_kept_imagery(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.reports.basemap as basemap

    tried: list[tuple[float, str | None]] = []

    def freeze(source: Any, extent: Any, crs: str, *, day: Any, **kw: Any) -> Any:
        tried.append((extent[0], day))
        if extent[0] != 1.0:
            raise basemap.BasemapUnavailable("offline")
        return ReportBasemap(jpeg=b"1", attribution="credit"), {
            "properties": {"datetime": "2026-06-12T11:52:29Z", "attribution": "credit"},
            "assets": {"image": {"href": ""}},
        }

    monkeypatch.setattr(basemap, "freeze", freeze)
    monkeypatch.setattr(basemap, "clear_day", lambda *a, **kw: "2026-06-12")
    runner = _phase(root, settings=ReportingSettings(basemap=COPERNICUS_SENTINEL2))[0]
    runner._imagery([_window(1.0)], "EPSG:5635")
    tried.clear()
    frozen = runner._imagery([_window(w) for w in (1.0, 2.0, 3.0, 4.0)], "EPSG:5635")
    assert tried == [(2.0, "2026-06-12")]  # the kept window's day, one attempt
    assert [b and b.jpeg for b in frozen] == [b"1", None, None, None]


def test_a_window_that_fails_leaves_the_others_their_imagery(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.reports.basemap as basemap

    def freeze(source: Any, extent: Any, crs: str, **kw: Any) -> Any:
        if extent[0] == 2.0:
            raise basemap.BasemapUnavailable("offline")
        return ReportBasemap(jpeg=b"%d" % extent[0], attribution="credit"), {
            "properties": {"datetime": "2026-06-12T11:52:29Z", "attribution": "credit"},
            "assets": {"image": {"href": ""}},
        }

    monkeypatch.setattr(basemap, "freeze", freeze)
    monkeypatch.setattr(basemap, "clear_day", lambda *a, **kw: "2026-06-12")
    runner = _phase(root, settings=ReportingSettings(basemap=COPERNICUS_SENTINEL2))[0]
    frozen = runner._imagery([_window(w) for w in (1.0, 2.0, 3.0)], "EPSG:5635")
    assert [b and b.jpeg for b in frozen] == [b"1", None, b"3"]


def test_a_source_that_gives_no_day_is_asked_once(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.reports.basemap as basemap

    asked: list[float] = []

    def clear_day(source: Any, extent: Any, crs: str, **kw: Any) -> str:
        asked.append(extent[0])
        raise basemap.BasemapUnavailable("offline")

    monkeypatch.setattr(basemap, "clear_day", clear_day)
    monkeypatch.setattr(basemap, "freeze", _refuse)
    runner = _phase(root, settings=ReportingSettings(basemap=COPERNICUS_SENTINEL2))[0]
    frozen = runner._imagery([_window(w) for w in (1.0, 2.0, 3.0)], "EPSG:5635")
    assert asked == [1.0] and frozen == [None, None, None]


_LATER = "01a1254c-0000-7000-8000-000000000001"


def _later_generation(root: Path) -> None:
    """A new data generation that left the report's inputs alone."""
    shutil.copytree(root / "snapshots" / GENERATION, root / "snapshots" / _LATER)


def _refuse(*a: Any, **kw: Any) -> Any:
    raise AssertionError("made again")


def test_a_later_generation_links_the_frozen_imagery(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Imagery is named by its window, so a generation drawing the same window
    takes the file an earlier one froze: nothing fetched, the same day drawn."""
    import ghsci.reports.basemap as basemap

    def freeze(source: Any, extent: Any, crs: str, **kw: Any) -> Any:
        credit = "Contains modified Copernicus Sentinel data 2026"
        return ReportBasemap(jpeg=b"\xff\xd8\xff frozen", attribution=credit), {
            "properties": {"datetime": "2026-06-12T11:52:29Z", "attribution": credit},
            "assets": {"image": {"href": ""}},
        }

    settings = ReportingSettings(basemap=COPERNICUS_SENTINEL2)
    monkeypatch.setattr(basemap, "freeze", freeze)
    runner = _phase(root, settings=settings)[0]
    runner._render = lambda *a: True  # type: ignore[method-assign]  # imagery only
    runner.dispatch()
    _later_generation(root)

    monkeypatch.setattr(basemap, "freeze", _refuse)
    runner = _phase(root, settings=settings, generation=_LATER)[0]
    runner._render = lambda *a: True  # type: ignore[method-assign]
    runner.dispatch()

    frozen = sorted(P.reports_dir(root, GENERATION).iterdir())
    assert len(frozen) == 4
    for image in frozen:
        linked = P.reports_dir(root, _LATER) / image.name
        assert linked.stat().st_ino == image.stat().st_ino, image.name


def test_a_later_generation_links_an_unchanged_report(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PDF is named by its inputs, so a generation whose report is the same
    takes the one an earlier generation rendered instead of rendering it."""
    _phase(root)[0].dispatch()
    _later_generation(root)
    monkeypatch.setattr("ghsci.reports.render.render_in_subprocess", _refuse)

    runner, progress, backend, _ = _phase(root, generation=_LATER)
    runner.dispatch()

    assert progress.run.status == "succeeded"
    [rendered] = P.reports_dir(root, GENERATION).glob("*.pdf")
    linked = P.reports_dir(root, _LATER) / rendered.name
    assert linked.stat().st_ino == rendered.stat().st_ino
    assert backend.assets[0]["storage_uri"] == linked.resolve().as_uri()


def test_without_imagery_the_maps_are_drawn_on_white(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ghsci.reports.basemap as basemap

    tried: list[bool] = []

    def fail(source: Any, extent: Any, crs: str, **kw: Any) -> Any:
        tried.append(True)
        raise basemap.BasemapUnavailable("offline")

    monkeypatch.setattr(basemap, "clear_day", fail)
    monkeypatch.setattr(basemap, "freeze", _refuse)
    runner, progress, _, _ = _phase(
        root, settings=ReportingSettings(basemap=COPERNICUS_SENTINEL2)
    )
    runner.dispatch()

    assert progress.run.status == "succeeded"
    # two windows, one attempt: neither waits on a source that just failed
    assert tried == [True]
    assert [p.suffix for p in P.reports_dir(root, GENERATION).iterdir()] == [".pdf"]


def test_a_language_that_cannot_be_rendered_fails_the_phase(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.reports import render

    real = render.render_in_subprocess

    def render_some(view: Any, files: Any, out: Path, **kw: Any) -> None:
        if ".es." in out.name:
            raise RenderFailed("no fonts")
        real(view, files, out, **kw)

    monkeypatch.setattr(render, "render_in_subprocess", render_some)
    runner, progress, backend, lineage = _phase(root, languages=("en", "es"))
    runner.dispatch()

    assert progress.run.status == "failed" and lineage[-1] == "failed"
    assert {t.node_ref: t.status for t in progress.task.rows.values()} == {
        "report.spatial.en": "succeeded",
        "report.spatial.es": "failed",
    }
    assert len(progress.incidents) == 1
    assert sorted((r.language, r.status) for r in backend.runs.values()) == [
        ("en", "succeeded"),
        ("es", "failed"),
    ]


def test_a_snapshot_that_cannot_be_read_fails_with_an_incident(root: Path) -> None:
    (root / "snapshots" / GENERATION / "manifest.json").unlink()
    runner, progress, backend, lineage = _phase(root)
    runner.dispatch()

    assert progress.run.status == "failed" and lineage == ["START", "failed"]
    assert [t.status for t in progress.task.rows.values()] == ["skipped"]
    assert len(progress.incidents) == 1 and backend.runs == {}


def test_a_cancelled_phase_renders_nothing_more(root: Path) -> None:
    forgotten: list[bool] = []
    runner, progress, backend, lineage = _phase(
        root,
        languages=("en", "es"),
        is_cancelled=lambda: True,
        forget_cancellation=lambda: forgotten.append(True),
    )
    runner.dispatch()

    assert progress.run.status == "cancelled" and lineage[-1] == "cancelled"
    assert [t.status for t in progress.task.rows.values()] == ["cancelled", "cancelled"]
    assert backend.runs == {}
    assert forgotten == [True]  # the run's cancel flag does not outlive it


def test_a_relaunch_adopts_its_tasks_and_skips_the_finished_ones(root: Path) -> None:
    runner, progress, backend, _ = _phase(root, languages=("en", "es"))
    en = P.task_id(runner._phase_run_id, "en")
    progress.task.rows[en].status = "succeeded"
    runner.prepare()  # a relaunch: the rows are kept, not planned again
    runner.dispatch()

    assert progress.run.status == "succeeded"
    assert [r.language for r in backend.runs.values()] == ["es"]


def test_a_project_without_reports_renders_none(root: Path) -> None:
    runner, progress, backend, lineage = _phase(root, templates=())
    runner.dispatch()

    assert progress.run.status == "succeeded" and lineage == ["START", "succeeded"]
    assert progress.task.rows == {} and _materialized == [] and backend.runs == {}


def test_a_store_refusing_a_write_still_settles_the_phase(root: Path) -> None:
    """The launcher only logs what escapes ``dispatch``; a phase left running
    would wait forever."""
    backend = _ProjectBackend()

    def refuse(*a: Any) -> None:
        raise RuntimeError("database is locked")

    backend.report_run.ensure_definition = refuse
    runner, progress, _, lineage = _phase(root, backend=backend)
    runner.dispatch()

    assert progress.run.status == "failed" and lineage == ["START", "failed"]
    assert [t.status for t in progress.task.rows.values()] == ["skipped"]
    assert len(progress.incidents) == 1


def test_staged_uploads_are_removed_once_read(tmp_path: Path) -> None:
    """The photographs and boundary layers a report reads are copied out of the
    uploads sandbox for one context build, and the copies removed after it."""
    from ghsci.workflow.phase_thunks import _sandboxed_reader

    uploads, staging = tmp_path / "uploads", tmp_path / "staging"
    uploads.mkdir()
    (uploads / "cover.jpg").write_bytes(b"\xff\xd8\xff cover")
    paths = SimpleNamespace(
        uploads_dir=uploads, staging_dir=staging, uploads_max_size_bytes=None
    )
    with _sandboxed_reader(paths)() as local_path:
        staged = Path(local_path(str(uploads / "cover.jpg"), "reporting.cover_image"))
        assert staged.read_bytes() == b"\xff\xd8\xff cover"
        assert staging in staged.parents
    assert list(staging.iterdir()) == []


def test_a_generation_s_reports_go_with_its_snapshot(root: Path) -> None:
    """Retention follows the snapshots': reports of a generation no longer
    snapshotted are removed, the current generation's kept."""
    pruned = root / "reports" / "01a10000-0000-7000-8000-000000000000"
    pruned.mkdir(parents=True)
    (pruned / "spatial.en.0123456789ab.pdf").write_bytes(b"%PDF- old")
    kept = root / "reports" / "01a10000-0000-7000-8000-000000000001"
    kept.mkdir()
    (root / "snapshots" / kept.name).mkdir()  # still snapshotted

    _phase(root)[0].dispatch()

    assert not pruned.exists() and kept.exists()
    assert list(P.reports_dir(root, GENERATION).glob("spatial.en.*.pdf"))


def test_each_language_keeps_its_newest_two_renderings(root: Path) -> None:
    import os

    directory = P.reports_dir(root, GENERATION)
    directory.mkdir(parents=True)
    older, previous = (
        directory / f"spatial.en.{rev}.pdf" for rev in ("a" * 12, "b" * 12)
    )
    for age, pdf in ((200, older), (100, previous)):
        pdf.write_bytes(b"%PDF- earlier")
        os.utime(pdf, (pdf.stat().st_atime - age, pdf.stat().st_mtime - age))

    _phase(root)[0].dispatch()

    names = sorted(p.name for p in directory.glob("spatial.en.*.pdf"))
    assert len(names) == 2 and previous.name in names and older.name not in names


def test_a_rendering_used_again_is_not_pruned(root: Path) -> None:
    """An unchanged report is not rendered again but touched, so retention
    counts it as this run's, however old its file."""
    import os

    _phase(root)[0].dispatch()
    directory = P.reports_dir(root, GENERATION)
    (current,) = directory.glob("spatial.en.*.pdf")
    os.utime(current, (0, 0))  # rendered long ago
    for rev in ("a" * 12, "b" * 12):  # two renderings since, of other settings
        (directory / f"spatial.en.{rev}.pdf").write_bytes(b"%PDF- other")

    _phase(root)[0].dispatch()

    assert current.exists()
    assert len(list(directory.glob("spatial.en.*.pdf"))) == 2


def test_a_failed_run_prunes_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The previous publication stays listed after a failure: its files stay."""
    from ghsci.reports import render

    def fail(*a: Any, **kw: Any) -> None:
        raise RenderFailed("no fonts")

    pruned = root / "reports" / "01a10000-0000-7000-8000-000000000000"
    pruned.mkdir(parents=True)
    monkeypatch.setattr(render, "render_in_subprocess", fail)
    runner, progress, _, _ = _phase(root)
    runner.dispatch()

    assert progress.run.status == "failed" and pruned.exists()


def test_the_deployment_s_fonts_reach_the_render(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.reports import render

    seen: list[Any] = []
    real = render.render_in_subprocess

    def recording(view: Any, files: Any, out: Path, **kw: Any) -> None:
        seen.append(kw.get("font_paths"))
        real(view, files, out)

    monkeypatch.setattr(render, "render_in_subprocess", recording)
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    runner, progress, _, _ = _phase(
        root, settings=ReportingSettings(basemap=None, fonts_dir=fonts)
    )
    runner.dispatch()

    assert progress.run.status == "succeeded" and seen == [(fonts,)]


def test_the_about_page_states_what_the_results_and_the_generation_record(
    root: Path,
) -> None:
    runner, *_ = _phase(root)
    about = runner._context()[0].about
    assert about is not None
    method = methodology_identity(resolve_methodology("legacy_v4_16"))
    assert [(m.label, m.policy_sha256) for m in about.methods] == [
        (method["label"], method["policy_sha256"])
    ]
    assert about.software == ["215febb/0.1.0"]
    assert about.osm_replication == datetime(2026, 10, 1, 20, 21, 2, tzinfo=UTC)
    assert about.population == "GHSL GHS-POP R2023A (100 m), 2025"
    assert about.timetables is not None
    assert (about.timetables.start, about.timetables.end) == ("07:00", "19:00")
    assert about.timetables.days == [0, 1, 2, 3, 4]
    assert about.grain_m == 100.0  # the example's legacy grid
    assert [c.role for c in about.credits] == ["osm", "population", "gtfs"]
    assert about.credits[1].doi == "10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"


@pytest.mark.parametrize(
    ("report_by_areas", "expected"), [(True, "legacy_v4_16"), (False, None)]
)
def test_the_areas_read_the_methodology_the_results_were_computed_with(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    report_by_areas: bool,
    expected: str | None,
) -> None:
    """The project now names another methodology; the report states what its
    published results record (``legacy_v4_16``, the fake result sets'). Only a
    report by areas reads it: any other project's inputs stay as they are."""
    import ghsci.reports.build as B
    import ghsci.spatial.snapshots as snapshots

    monkeypatch.setattr(snapshots, "materialize_generation_snapshots", lambda **_: None)
    root = write_snapshot(
        tmp_path / "artifacts", REGION_VALUES | {"region_population": 1000.0}
    )
    seen: list[Any] = []
    build_context = B.build_context

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("methodology"))
        return build_context(*args, **kwargs)

    monkeypatch.setattr(B, "build_context", spy)
    runner, *_ = _phase(root)
    runner._project = runner._project.model_copy(
        update={
            "methodology": "legacy_v0",
            "custom_areas": CustomAreasConfig(
                path="areas.gpkg", report_by_areas=report_by_areas
            ),
        }
    )
    runner._context()
    assert seen == [expected]


def test_the_report_phase_passes_the_run_s_heat_method(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report credits heat by the method its run recorded."""
    import ghsci.reports.about as about
    import ghsci.reports.build as B
    import ghsci.spatial.snapshots as snapshots

    monkeypatch.setattr(snapshots, "materialize_generation_snapshots", lambda **_: None)
    root = write_snapshot(
        tmp_path / "artifacts", REGION_VALUES | {"region_population": 1000.0}
    )
    seen: list[Any] = []
    build_context = B.build_context

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("heat_method"))
        return build_context(*args, **kwargs)

    monkeypatch.setattr(B, "build_context", spy)
    monkeypatch.setattr(about, "heat_run_method", lambda b, g: "legacy_open")
    runner, *_ = _phase(root)
    runner._context()
    assert seen == ["legacy_open"]
