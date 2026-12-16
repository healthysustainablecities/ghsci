"""A loader step writes grid layers with its rows, and is reused only while they
stand (ADR 0028, decisions 4, 7 and 9)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

import pytest

from ghsci.loaders import LoaderRunner, loader_registry, source_loader
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci.storage.ids import FeatureId, RunId, new_row_id
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.grid import grid_batch, grid_source, layer_write, write_grid

pytestmark = pytest.mark.contract

_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"
_SEASON = {"hot_season_start": "2023-06-20", "hot_season_end": "2023-09-18"}


class Places(NamedTuple):
    """The squares and the region: features other loaders keep."""

    squares: list[FeatureId]
    region: FeatureId


@pytest.fixture
def home(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield b


@pytest.fixture
def backend(home: Any) -> Any:
    return open_project(home).backend


@pytest.fixture
def places(backend: Any) -> Places:
    squares = write_grid(backend, {"a": (0, 0), "b": (0, 1)})
    region = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    [row] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                id=FeatureId(new_row_id()),
                feature_type_id=region.id,
                type_slug="region",
                source_id=grid_source(backend).id,
                ingestion_run_id=ingestion_run(backend),
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref="region",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return Places(list(squares.values()), row.id)


def _season_rows(backend: Any, places: Places) -> list[ObservationWrite]:
    return [
        ObservationWrite(
            feature_id=places.region,
            source_id=grid_source(backend).id,
            ingestion_run_id=ingestion_run(backend),
            attribute_key=key,
            value_type="text",
            value_text=day,
            valid_from=datetime.now(UTC),
        )
        for key, day in _SEASON.items()
    ]


def _stored_season(backend: Any) -> dict[str, str]:
    return {
        row.attribute_key: row.value_text
        for row in backend.observation.list_current_observations(
            attribute_key=None, feature_type_slug="region"
        )
    }


# ---- the batch ------------------------------------------------------------


def test_layers_and_rows_land_together_or_not_at_all(
    backend: Any, places: Places
) -> None:
    layer = layer_write(backend, "lst_c", dict.fromkeys(places.squares, 30.0))
    not_a_square = layer_write(backend, "utfvi", {places.region: 1.0})
    batch = CuratedWriteBatch(
        observations=_season_rows(backend, places), grid_layers=[layer]
    )

    # A later write of the same transaction fails.
    with pytest.raises(RuntimeError, match="later"), backend.unit_of_work():
        backend.apply_curated_write_batch(batch)
        raise RuntimeError("later")
    assert backend.grid_layers.input("lst_c") is None
    assert _stored_season(backend) == {}

    # Another layer of the same batch fails.
    with pytest.raises(ValueError, match="not a square"):
        backend.apply_curated_write_batch(
            batch.model_copy(update={"grid_layers": [layer, not_a_square]})
        )
    assert backend.grid_layers.input("lst_c") is None
    assert _stored_season(backend) == {}

    backend.apply_curated_write_batch(batch)
    assert backend.grid_layers.values("lst_c") == dict.fromkeys(places.squares, 30.0)
    assert _stored_season(backend) == _SEASON


def test_a_key_retired_elsewhere_keeps_its_layer(backend: Any, places: Places) -> None:
    values = dict.fromkeys(places.squares, 0.5)
    backend.apply_curated_write_batch(
        CuratedWriteBatch(grid_layers=[layer_write(backend, "ndvi_mean", values)])
    )

    backend.apply_curated_write_batch(
        CuratedWriteBatch(retired_observation_scopes=[("region", "ndvi_mean")])
    )
    assert backend.grid_layers.values("ndvi_mean") == values

    backend.apply_curated_write_batch(
        CuratedWriteBatch(retired_observation_scopes=[("grid_cell", "ndvi_mean")])
    )
    assert backend.grid_layers.input("ndvi_mean") is None


def _number(
    backend: Any, feature_id: FeatureId, key: str, value: float = 1.0
) -> ObservationWrite:
    return ObservationWrite(
        feature_id=feature_id,
        source_id=grid_source(backend).id,
        ingestion_run_id=ingestion_run(backend),
        attribute_key=key,
        value_type="numeric",
        value_numeric=value,
        valid_from=datetime.now(UTC),
    )


def _rows(backend: Any, type_slug: str) -> dict[str, float | None]:
    return {
        o.attribute_key: o.value_numeric
        for o in backend.observation.list_current_observations(
            feature_type_slug=type_slug
        )
    }


def test_no_observation_on_the_grid_is_accepted(backend: Any, places: Places) -> None:
    on_region = _number(backend, places.region, "ndvi_mean")
    for key in ("lst_c", "population_total"):
        on_square = _number(backend, places.squares[1], key)
        with pytest.raises(ValueError, match=key):
            backend.apply_curated_write_batch(
                CuratedWriteBatch(observations=[on_region, on_square])
            )
    assert _rows(backend, "region") == _rows(backend, "grid_cell") == {}

    # A square the same batch brings is a square too.
    squares = grid_batch(backend, {"new": (0, 0)}).materialize()
    [new] = squares.features
    with pytest.raises(ValueError, match="population_total"):
        backend.apply_curated_write_batch(
            squares.model_copy(
                update={"observations": [_number(backend, new.id, "population_total")]}
            )
        )

    # The columnar form has nowhere to put one.
    assert "observations" not in {f.name for f in fields(ColumnarCuratedBatch)}

    # The same key elsewhere is a row, as ever.
    backend.apply_curated_write_batch(CuratedWriteBatch(observations=[on_region]))
    assert _rows(backend, "region") == {"ndvi_mean": 1.0}


@pytest.mark.parametrize("columnar", [True, False])
def test_layers_land_under_the_ids_their_squares_were_stored_with(
    backend: Any, columnar: bool
) -> None:
    """A batch names its squares by ids of its own; a square that changed is stored
    under another."""

    def write(cells: dict[str, tuple[int, int]], people: list[float | None]) -> Any:
        batch = grid_batch(backend, cells)
        given = dict(zip(batch.features.ids, people, strict=True))
        batch.grid_layers.append(layer_write(backend, "population_total", given))
        return backend.apply_curated_write_batch(
            batch if columnar else batch.materialize()
        )

    write({"a": (0, 0), "b": (0, 1)}, [1.0, 2.0])
    applied = write({"a": (0, 0), "b": (0, 2)}, [3.0, None])

    stored = {
        s.source_record_ref: s.id
        for s in backend.feature.list_current_features(feature_type_slug="grid_cell")
    }
    want = {stored["a"]: 3.0, stored["b"]: None}
    layers = backend.grid_layers
    assert layers.values("population_total", include_nulls=True) == want
    assert applied["grid_layers"] == {"population_total": want}


def test_retiring_a_key_on_the_grid_leaves_the_others(
    backend: Any, places: Places
) -> None:
    backend.apply_curated_write_batch(
        CuratedWriteBatch(
            observations=[_number(backend, places.region, "green_share", 0.5)],
            grid_layers=[
                layer_write(backend, key, dict.fromkeys(places.squares, 0.25))
                for key in ("green_share", "ndvi_mean")
            ],
        )
    )

    backend.apply_curated_write_batch(
        CuratedWriteBatch(retired_observation_scopes=[("grid_cell", "green_share")])
    )

    assert _rows(backend, "region") == {"green_share": 0.5}
    assert backend.grid_layers.keys() == ["ndvi_mean"]


# ---- the step -------------------------------------------------------------


class Step:
    """One loader, run with the settings it is given: it writes the layer ``key``
    with ``value`` on every square, retires the other key, and leaves the same two
    rows on the region whatever the settings."""

    KEYS = ("lst_c", "utfvi")

    def __init__(self, backend: Any, places: Places, scratch: Path) -> None:
        self.backend = backend
        self.places = places
        self.derive_calls = 0
        step = self

        @source_loader(
            provider="derived",
            integration_role="heat",
            upstream_loaders=[],
            transformation_steps=["derive"],
            standardized_contract="raster_v1",
        )
        class _Heat:
            def derive(
                self, ctx: LoaderContext, upstreams: dict[str, Any]
            ) -> CuratedWriteBatch:
                step.derive_calls += 1
                return step.batch(ctx)

        self._loader = _Heat
        self._runner = LoaderRunner(
            project_backend=backend,
            project_id=backend.project_id,
            config_snapshot_id=backend.contract_snapshot_id,
            phase_run_id=RunId(uuid4()),
            scratch_dir=scratch,
            registry=loader_registry,
        )

    def batch(self, ctx: LoaderContext) -> CuratedWriteBatch:
        key = ctx.params["key"]
        return CuratedWriteBatch(
            observations=_season_rows(self.backend, self.places),
            grid_layers=[
                layer_write(
                    self.backend,
                    key,
                    dict.fromkeys(self.places.squares, ctx.params["value"]),
                )
            ],
            retired_observation_scopes=[
                ("region", "ndvi_mean"),
                *(("grid_cell", other) for other in self.KEYS if other != key),
            ],
        )

    def run(self, value: float, key: str = "lst_c", **more: Any) -> LoaderRunResult:
        return self._runner.run(
            [self._loader],
            sources={"heat": grid_source(self.backend).id},
            params_by_role={"heat": {"value": value, "key": key, **more}},
        )["heat"]

    def manifest(self, result: LoaderRunResult) -> Any:
        return self.backend.loader_manifest.get_manifest(str(result.ingestion_run_id))


@pytest.fixture
def step(
    backend: Any, places: Places, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Step:
    monkeypatch.setattr(loader_registry, "_loaders", {})
    return Step(backend, places, tmp_path / "scratch")


def test_the_manifest_names_the_layers_written_and_retired(
    backend: Any, step: Step
) -> None:
    digests = step.manifest(step.run(1.0)).feature_digests

    layers = {k: v for k, v in digests.items() if k.startswith("grid_layer:")}
    assert backend.grid_layers.digest("lst_c") is not None
    assert layers == {
        "grid_layer:lst_c": backend.grid_layers.digest("lst_c"),
        "grid_layer:utfvi": "",
    }


def test_an_unchanged_step_is_still_reused(step: Step) -> None:
    first, second = step.run(1.0), step.run(1.0)

    assert step.derive_calls == 1
    assert second.output_identity == first.output_identity is not None


def test_a_return_to_an_earlier_setting_does_not_keep_the_other_layers(
    backend: Any, step: Step
) -> None:
    for value in (1.0, 2.0, 1.0):
        step.run(value)

    assert set(backend.grid_layers.values("lst_c").values()) == {1.0}


def test_a_key_written_by_another_setting_is_retired_on_return(
    backend: Any, step: Step
) -> None:
    for key in ("lst_c", "utfvi", "lst_c"):
        step.run(1.0, key)
        assert backend.grid_layers.keys() == [key]


def test_a_layer_back_after_it_was_retired_is_retired_again(
    backend: Any, step: Step
) -> None:
    """The step's own layer still stands: only the absence it recorded is broken."""
    step.run(1.0, "lst_c")
    backend.grid_layers.put(
        layer_write(backend, "utfvi", dict.fromkeys(step.places.squares, 9.0))
    )

    step.run(1.0, "lst_c")

    assert backend.grid_layers.keys() == ["lst_c"]


def test_a_deleted_file_is_made_again(home: Any, backend: Any, step: Step) -> None:
    step.run(1.0)
    folder = home.project_lifecycle.artifacts_dir(backend.project_id) / "grid"
    (folder / f"{backend.grid_layers.digest('lst_c')}.tif").unlink()

    step.run(1.0)

    assert step.derive_calls == 2
    assert set(backend.grid_layers.values("lst_c").values()) == {1.0}


def test_what_a_consumer_is_keyed_on_moves_only_with_the_layers(step: Step) -> None:
    first, same, other = step.run(1.0), step.run(1.0, note="x"), step.run(2.0)

    assert step.derive_calls == 3
    assert first.output_identity is not None
    assert same.output_identity == first.output_identity
    assert other.output_identity not in (None, first.output_identity)


def test_a_layer_that_is_not_there_after_the_apply_is_not_recorded(
    home: Any, backend: Any, step: Step, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manifest says what the store holds, not what the batch held."""
    folder = home.project_lifecycle.artifacts_dir(backend.project_id) / "grid"
    apply = backend.apply_curated_write_batch

    def apply_then_lose_the_file(batch: CuratedWriteBatch) -> Any:
        applied = apply(batch)
        for path in folder.glob("*.tif"):
            path.unlink()
        return applied

    monkeypatch.setattr(backend, "apply_curated_write_batch", apply_then_lose_the_file)
    result = step.run(1.0)

    assert step.manifest(result) is None
    assert result.output_identity is None


def test_a_key_retired_and_written_in_one_batch_is_stored(
    backend: Any, step: Step, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = step.batch

    def also_retires_its_own(ctx: LoaderContext) -> CuratedWriteBatch:
        batch = plain(ctx)
        batch.retired_observation_scopes.append(("grid_cell", ctx.params["key"]))
        return batch

    monkeypatch.setattr(step, "batch", also_retires_its_own)
    digests = step.manifest(step.run(1.0)).feature_digests

    assert set(backend.grid_layers.values("lst_c").values()) == {1.0}
    assert digests["grid_layer:lst_c"] == backend.grid_layers.digest("lst_c")


def test_a_grid_layer_key_has_no_row_digest(
    step: Step, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step that found nothing: its manifest names each emptied scope once."""
    nothing = CuratedWriteBatch(
        retired_observation_scopes=[("region", "ndvi_mean"), ("grid_cell", "ndvi_mean")]
    )
    monkeypatch.setattr(step, "batch", lambda _ctx: nothing)

    assert set(step.manifest(step.run(1.0)).feature_digests) == {
        "observation:region:ndvi_mean",
        "grid_layer:ndvi_mean",
    }


def test_a_batch_of_layers_alone_is_counted_and_not_empty(
    step: Step, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    plain = step.batch
    monkeypatch.setattr(
        step, "batch", lambda ctx: plain(ctx).model_copy(update={"observations": []})
    )
    recorder = TaskPerformanceRecorder()
    with (
        caplog.at_level(logging.WARNING, logger="ghsci.loaders.runner"),
        bind_task_performance(recorder),
    ):
        step.run(1.0)

    assert not [
        r for r in caplog.records if getattr(r, "event", "") == "loader_empty_batch"
    ]
    counters = recorder.snapshot().counters
    assert counters["grid_layers"] == 1 and counters["observations"] == 0
