"""Run-scoped input cache: single-flight, immutable payloads, parity.

The cache may only ever change HOW MANY times the backend is asked — never
what a resolver returns. These tests pin both properties plus the
mutation-safety contract (a kernel that mutates a shared payload must fail
loudly, not corrupt a sibling's input).
"""

from __future__ import annotations

import threading
from typing import Any

import pytest

from ghsci.indicators._input_cache import RunScopedInputCache, freeze
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance

pytestmark = pytest.mark.unit


def test_concurrent_loads_of_one_key_collapse_to_a_single_flight() -> None:
    cache = RunScopedInputCache()
    loads = 0
    gate = threading.Barrier(4)
    results: list[Any] = []

    def load() -> list[int]:
        nonlocal loads
        loads += 1
        return [1, 2, 3]

    def worker() -> None:
        gate.wait()
        results.append(cache.get_or_load(("features", "sample_point"), load))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert loads == 1
    assert len(results) == 4
    assert all(r is results[0] for r in results), "callers must share one copy"


def test_payloads_are_frozen_and_mutation_fails_loudly() -> None:
    cache = RunScopedInputCache()
    rows = cache.get_or_load(("rows",), lambda: [1, 2])
    values = cache.get_or_load(("values",), lambda: {"a": 1.0})

    assert isinstance(rows, tuple)
    with pytest.raises(TypeError):
        values["b"] = 2.0
    # Scalars and None pass through untouched.
    assert freeze(None) is None
    assert freeze(42) == 42


def test_frozen_dicts_are_real_dicts() -> None:
    """The Turin regression: MappingProxyType is NOT a dict, so the input
    fingerprint's ``isinstance(resolved.data, dict)`` values branch missed it
    and iterated the dict KEYS as rows — 'UUID' object has no attribute
    'value_numeric' on both density producers and sp_access_pt_any_score.
    Frozen payloads must satisfy every dict contract except mutation."""
    import json

    frozen = freeze({"a": 1.0, "b": None})
    assert isinstance(frozen, dict)
    assert frozen.get("a") == 1.0
    assert sorted(frozen.items()) == [("a", 1.0), ("b", None)]
    assert json.loads(json.dumps(frozen)) == {"a": 1.0, "b": None}
    assert dict(frozen) == {"a": 1.0, "b": None}
    for method in ("pop", "popitem", "clear"):
        with pytest.raises(TypeError):
            getattr(frozen, method)()
    with pytest.raises(TypeError):
        frozen.update({"c": 2})
    with pytest.raises(TypeError):
        frozen.setdefault("c", 2)
    with pytest.raises(TypeError):
        del frozen["a"]


def test_hits_and_misses_attribute_to_the_bound_task_recorder() -> None:
    cache = RunScopedInputCache()
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        cache.get_or_load(("k",), lambda: [1])
        cache.get_or_load(("k",), lambda: [2])
        cache.get_or_load(("other",), lambda: [3])
    counters = recorder.snapshot().counters
    assert counters["input_cache_miss"] == 2
    assert counters["input_cache_hit"] == 1


def test_clear_releases_entries() -> None:
    cache = RunScopedInputCache()
    cache.get_or_load(("k",), lambda: list(range(1000)))
    assert len(cache) == 1
    cache.clear()
    assert len(cache) == 0
    reloaded: list[int] = cache.get_or_load(("k",), lambda: [7])
    assert reloaded == (7,)


class _CountingBackend:
    """Counts repository reads behind the two hot resolver paths."""

    class _Feature:
        def __init__(self, counts: dict[str, int]) -> None:
            self._counts = counts

        def list_current_features(self, *, feature_type_slug: str, scenario_id):
            self._counts[f"features:{feature_type_slug}"] = (
                self._counts.get(f"features:{feature_type_slug}", 0) + 1
            )
            return []

        def list_current_feature_attribute(
            self, *, feature_type_slug: str, attribute_key: str, scenario_id
        ):
            self._counts[f"attr:{feature_type_slug}:{attribute_key}"] = (
                self._counts.get(f"attr:{feature_type_slug}:{attribute_key}", 0) + 1
            )
            return {}

    class _GridLayers:
        def __init__(self, counts: dict[str, int]) -> None:
            self._counts = counts

        def values(self, key: str, *, include_nulls: bool):
            self._counts[f"layer:{key}"] = self._counts.get(f"layer:{key}", 0) + 1
            return {"f1": 10.0}

        def digest(self, key: str) -> str:
            return "d"

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.feature = self._Feature(self.counts)
        self.grid_layers = self._GridLayers(self.counts)


def test_resolver_queries_each_shared_projection_once() -> None:
    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.indicators.idl import FeatureInput, ObservationInput

    class _Spec:
        slug = "fake"
        inputs = {
            "points": FeatureInput(feature_type_slug="sample_point"),
            "pop": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
                projection="values",
            ),
        }

    backend = _CountingBackend()
    cache = RunScopedInputCache()
    resolver = InputResolver(backend, registry=None, input_cache=cache)  # type: ignore[arg-type]

    first = resolver.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]
    second = resolver.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]

    assert backend.counts == {
        "features:sample_point": 1,
        "layer:population_total": 1,
    }
    # Parity: both resolutions see identical data (the same shared copy).
    assert first["points"].data is second["points"].data
    assert dict(first["pop"].data) == dict(second["pop"].data) == {"f1": 10.0}

    # Without a cache the same resolver hits the backend per call.
    uncached_backend = _CountingBackend()
    uncached = InputResolver(uncached_backend, registry=None)  # type: ignore[arg-type]
    uncached.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]
    uncached.resolve(_Spec(), scenario_id=None)  # type: ignore[arg-type]
    assert uncached_backend.counts == {
        "features:sample_point": 2,
        "layer:population_total": 2,
    }


def test_resolver_uses_narrow_feature_count_pushdowns() -> None:
    """The grid count path must never fall back to geometry/row materialisation."""
    from types import SimpleNamespace

    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.indicators.idl import FeatureInput

    class _Feature:
        def list_current_feature_ids(self, **kwargs):
            return ["cell-1", "cell-2"]

        def list_current_spatial_features(self, **kwargs):
            return [("compact",)]

        def digest_current_features(self, *, feature_type_slug):
            return f"digest:{feature_type_slug}"

        def list_current_features(self, **kwargs):
            raise AssertionError("wide feature read must not run")

    class _Relationships:
        def count_current_children_by_parent(self, **kwargs):
            return {"cell-1": 3}

        def digest_current_relationship_lineage(self, **kwargs):
            return "digest:relationships"

    backend = SimpleNamespace(
        feature=_Feature(),
        feature_relationship=_Relationships(),
        feature_type=SimpleNamespace(
            get_by_slug=lambda slug: SimpleNamespace(parent_type_slug="grid_cell")
        ),
    )

    class _Spec:
        slug = "grid_sample_point_count"
        inputs = {
            "cells": FeatureInput(feature_type_slug="grid_cell", projection="ids"),
            "pts": FeatureInput(
                feature_type_slug="sample_point",
                grouped_by="grid_cell",
                aggregation="count",
            ),
        }

    resolved = InputResolver(backend, registry=None).resolve(  # type: ignore[arg-type]
        _Spec(),
        scenario_id=None,  # type: ignore[arg-type]
    )
    assert resolved["cells"].data == ["cell-1", "cell-2"]
    assert resolved["pts"].data == {"cell-1": 3}
    assert resolved["pts"].relationships == []
    assert resolved["pts"].database_digests == {
        "features": "digest:sample_point",
        "relationships": "digest:relationships",
        "parents": "digest:grid_cell",
    }

    spatial_spec = SimpleNamespace(
        slug="spatial",
        inputs={
            "points": FeatureInput(
                feature_type_slug="sample_point", projection="spatial"
            )
        },
    )
    spatial = InputResolver(backend, registry=None).resolve(  # type: ignore[arg-type]
        spatial_spec, scenario_id=None
    )
    assert spatial["points"].data == [("compact",)]
    assert spatial["points"].database_digests == {"features": "digest:sample_point"}


def test_scenario_feature_count_resolves_to_counts_not_grouped_rows() -> None:
    """The scenario twin of the pushdown above must deliver the SAME SHAPE.

    The SQL count is baseline-only, so a scenario used to fall through to the
    grouped-rows path, which ignores ``aggregation`` entirely — the kernel got
    ``dict[parent, list[FeatureRow]]`` where it does arithmetic on a number.

    The overlay here exercises both directions, because the feature and
    relationship overlays are independent: ``p2`` is removed while its containment
    edge survives (counting edges would still count it), and ``p3`` is added with a
    ``relationship_add`` placing it in cell-2 (counting baseline rows would miss
    it). Only the effective intersection gives cell-1 → 1, cell-2 → 2.
    """
    from types import SimpleNamespace
    from uuid import uuid4

    from ghsci.indicators import indicator_registry
    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.indicators.builtins.city_profile import (
        grid_sample_point_count as compute_grid_sample_point_count,
    )
    from ghsci.storage.ids import ScenarioId

    def _feature(fid: str) -> Any:
        return SimpleNamespace(id=fid, ingestion_run_id=f"ing-{fid}")

    def _edge(parent: str, child: str) -> Any:
        return SimpleNamespace(
            id=f"rel-{parent}-{child}",
            parent_feature_id=parent,
            child_feature_id=child,
            derived_from_ingestion_run_id=f"ing-rel-{child}",
        )

    # Post-overlay: p2 removed, p3 added. cell-3 has no points at all.
    overlaid = {
        "sample_point": [_feature("p1"), _feature("p3"), _feature("p4")],
        "grid_cell": [_feature("cell-1"), _feature("cell-2"), _feature("cell-3")],
    }

    class _Feature:
        def list_current_features(self, *, feature_type_slug, scenario_id):
            assert scenario_id is not None, "scenario read must carry the scenario"
            return overlaid[feature_type_slug]

    class _Relationships:
        def list_relationships_by_kind(self, *, scenario_id, **_: Any):
            assert scenario_id is not None
            # ``p2``'s edge outlives the feature_remove — the overlays are separate.
            return [
                _edge("cell-1", "p1"),
                _edge("cell-1", "p2"),
                _edge("cell-2", "p3"),
                _edge("cell-2", "p4"),
            ]

        def count_current_children_by_parent(self, **_: Any):
            raise AssertionError("baseline SQL count cannot see the overlay")

    backend = SimpleNamespace(
        feature=_Feature(),
        feature_relationship=_Relationships(),
        feature_type=SimpleNamespace(
            get_by_slug=lambda slug: SimpleNamespace(parent_type_slug="grid_cell")
        ),
    )

    spec = indicator_registry.get_spec("grid_sample_point_count")
    resolved = InputResolver(backend, registry=indicator_registry).resolve(  # type: ignore[arg-type]
        spec, scenario_id=ScenarioId(uuid4())
    )

    assert resolved["pts"].data == {"cell-1": 1, "cell-2": 2}
    assert resolved["pts"].strategy == "feature_count_python"
    # Lineage still rides the sidecar (no baseline-only digests under a scenario).
    assert len(resolved["pts"].relationships) == 4
    assert resolved["pts"].database_digests == {}

    # The consumer is the point: it does ``pts_by_cell.get(cell_id, 0)`` and puts
    # the result straight into a numeric result row.
    batch = compute_grid_sample_point_count(
        None,  # type: ignore[arg-type]
        {alias: item.data for alias, item in resolved.items()},
        None,
    )
    assert dict(zip(batch.feature_ids, batch.values, strict=True)) == {
        "cell-1": 1,
        "cell-2": 2,
        "cell-3": 0,
    }


def _resolve_parents_under_scenario(
    points: list[str], edges: list[tuple[str, str]]
) -> Any:
    """The grid access score's ``sample_point_cells`` (``aggregation="parent"``)
    resolved under a scenario whose overlaid sample points are ``points`` and whose
    overlaid containment edges are ``edges`` (parent, child)."""
    from types import SimpleNamespace
    from uuid import uuid4

    from ghsci.indicators import indicator_registry
    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.storage.ids import ScenarioId

    def _feature(fid: str) -> Any:
        return SimpleNamespace(id=fid, ingestion_run_id=f"ing-{fid}")

    overlaid = {
        "sample_point": [_feature(p) for p in points],
        "grid_cell": [_feature("cell-1"), _feature("cell-2"), _feature("cell-3")],
    }

    class _Feature:
        def list_current_features(self, *, feature_type_slug, scenario_id):
            assert scenario_id is not None, "scenario read must carry the scenario"
            return overlaid[feature_type_slug]

    class _Relationships:
        def list_relationships_by_kind(self, *, scenario_id, **_: Any):
            assert scenario_id is not None
            return [
                SimpleNamespace(
                    id=f"rel-{parent}-{child}",
                    parent_feature_id=parent,
                    child_feature_id=child,
                    derived_from_ingestion_run_id=f"ing-rel-{child}",
                )
                for parent, child in edges
            ]

        def current_parent_by_child(self, **_: Any):
            raise AssertionError("the baseline SQL map cannot see the overlay")

    backend = SimpleNamespace(
        feature=_Feature(),
        feature_relationship=_Relationships(),
        feature_type=SimpleNamespace(
            get_by_slug=lambda slug: SimpleNamespace(parent_type_slug="grid_cell")
        ),
    )
    spec = indicator_registry.get_spec("pct_access_500m_bar_score")
    resolver = InputResolver(backend, registry=indicator_registry)  # type: ignore[arg-type]
    resolved = resolver._resolve_feature(
        spec,
        "sample_point_cells",
        spec.inputs["sample_point_cells"],  # type: ignore[arg-type]
        ScenarioId(uuid4()),
    )
    return spec, resolved


_OVERLAY_EDGES = [
    ("cell-1", "p1"),
    ("cell-1", "p2"),
    ("cell-2", "p3"),
    ("cell-2", "p4"),
]


def test_scenario_feature_parents_resolve_to_the_effective_map() -> None:
    """The scenario twin of the parent pushdown, over the count test's overlay:
    ``p2`` is removed while its edge survives, ``p3`` is added with an edge. The map
    is what ``current_parent_by_child`` gives on the effective state: each overlaid
    point to its overlaid edge's square, ``p2`` absent."""
    _, resolved = _resolve_parents_under_scenario(["p1", "p3", "p4"], _OVERLAY_EDGES)
    assert resolved.data == {"p1": "cell-1", "p3": "cell-2", "p4": "cell-2"}
    assert resolved.strategy == "feature_parent_python"
    assert resolved.database_digests == {}
    assert len(resolved.relationships) == 4


def test_scenario_feature_parents_fingerprint_their_map() -> None:
    """Removing a point whose edge survives changes no relationship lineage, only
    the map: the fingerprint must still move."""
    from ghsci.indicators._input_fingerprint import compute_input_fingerprint

    def fingerprint(points: list[str]) -> str:
        spec, resolved = _resolve_parents_under_scenario(points, _OVERLAY_EDGES)
        return compute_input_fingerprint(
            spec, {}, {"sample_point_cells": resolved}, scenario_id=None
        )

    assert fingerprint(["p1", "p2", "p3", "p4"]) != fingerprint(["p1", "p3", "p4"])
    assert fingerprint(["p1", "p3", "p4"]) == fingerprint(["p1", "p3", "p4"])


def test_grouped_indicator_result_uses_database_proofs_not_lineage_rows() -> None:
    """All thirteen mean rollups share this resolver path."""
    from types import SimpleNamespace

    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.indicators.idl import IndicatorResultInput

    upstream = SimpleNamespace(id="rs-upstream", input_fingerprint="fp-upstream")

    class _Feature:
        def digest_current_features(self, *, feature_type_slug):
            return f"feature-generation:{feature_type_slug}"

        def list_current_features(self, **kwargs):
            raise AssertionError("parent rows must not materialize")

    class _Relationships:
        def digest_current_relationship_lineage(self, **kwargs):
            return "relationship-generation:sample-grid"

        def list_relationship_lineage_by_kind(self, **kwargs):
            raise AssertionError("relationship lineage must not materialize")

    class _Results:
        def find_latest_succeeded_result_set(self, **kwargs):
            return upstream

        def aggregate_by_parent(self, *args, **kwargs):
            return {"grid-1": 2.5}

    class _Kernel:
        __indicator_spec__ = SimpleNamespace(result_grain="sample_point")

    backend = SimpleNamespace(
        feature=_Feature(),
        feature_relationship=_Relationships(),
        indicator_result=_Results(),
        feature_type=SimpleNamespace(
            get_by_slug=lambda slug: SimpleNamespace(parent_type_slug="grid_cell")
        ),
    )
    registry = SimpleNamespace(get=lambda slug: _Kernel())
    spec = SimpleNamespace(
        slug="local_walkability",
        inputs={
            "values": IndicatorResultInput(
                dependency_indicator_slug="sp_walkability_index",
                grouped_by="grid_cell",
                aggregation="mean",
            )
        },
    )

    resolved = InputResolver(backend, registry=registry).resolve(
        spec, scenario_id=None
    )["values"]

    assert resolved.data == {"grid-1": 2.5}
    assert resolved.relationships == []
    assert resolved.database_digests == {
        "upstream_result_set": "rs-upstream|fp-upstream",
        "relationships": "relationship-generation:sample-grid",
        "parents": "feature-generation:grid_cell",
    }


def test_many_weighted_averages_read_their_edges_people_and_shares_once() -> None:
    """Thirty averages of one run weigh by the same people: a read each would be
    thirty reads of a city."""
    from collections import Counter
    from types import SimpleNamespace

    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.indicators.idl import (
        FeatureAttributeInput,
        IndicatorResultInput,
        ObservationInput,
    )

    reads: Counter[str] = Counter()

    def read(name: str, answer: Any) -> Any:
        def call(*_: Any, **__: Any) -> Any:
            reads[name] += 1
            return answer

        return call

    edges = [
        SimpleNamespace(id=c, parent_feature_id="city", child_feature_id=c)
        for c in ("c1", "c2")
    ]
    backend = SimpleNamespace(
        feature=SimpleNamespace(
            list_current_feature_attribute=read("shares", {"c1": 1.0, "c2": 0.5}),
            digest_current_feature_attribute=read("shares digest", "a"),
            digest_current_features=read("parents digest", "p"),
            list_current_feature_ids=read("cities", ["city"]),
        ),
        feature_relationship=SimpleNamespace(
            list_relationship_lineage_by_kind=read("edges", edges),
            digest_current_relationship_lineage=read("edges digest", "e"),
        ),
        feature_type=SimpleNamespace(
            get_by_slug=lambda slug: SimpleNamespace(parent_type_slug="region")
        ),
        grid_layers=SimpleNamespace(
            values=read("people", {"c1": 100.0, "c2": 200.0}),
            digest=read("people digest", "w"),
            result_values=read("values", {"c1": 10.0, "c2": 40.0}),
        ),
        indicator_result=SimpleNamespace(
            find_latest_succeeded_result_set=lambda *, indicator_slug, **_: (
                SimpleNamespace(
                    id=indicator_slug,
                    input_fingerprint="fp",
                    lineage_json={},
                    grid_layer_digest=indicator_slug,
                )
            ),
        ),
    )
    grid = SimpleNamespace(__indicator_spec__=SimpleNamespace(result_grain="grid_cell"))
    resolver = InputResolver(
        backend,
        registry=SimpleNamespace(get=lambda slug: grid),  # type: ignore[arg-type]
        input_cache=RunScopedInputCache(),
    )
    for n in range(3):
        spec = SimpleNamespace(
            slug=f"city_{n}",
            inputs={
                "value": IndicatorResultInput(
                    dependency_indicator_slug=f"grid_{n}",
                    grouped_by="region",
                    aggregation="weighted_mean",
                    weight_input="people",
                    weight_multiplier_input="share",
                ),
                "people": ObservationInput(
                    attribute_key="population_total",
                    feature_type_slug="grid_cell",
                    grouped_by="region",
                ),
                "share": FeatureAttributeInput(
                    feature_type_slug="grid_cell",
                    attribute_key="analysis_region_overlap_fraction",
                ),
            },
        )
        got = resolver.resolve(spec, scenario_id=None)["value"]  # type: ignore[arg-type]
        assert got.data == {"city": 25.0}
        assert got.relationships == []  # the digests say what it read
        assert got.database_digests == {
            "upstream_result_set": f"layer:grid_{n}",
            "relationships": "e",
            "parents": "p",
            "weights": "w",
            "weight_multipliers": "a",
        }
    assert reads.pop("values") == 3
    assert set(reads.values()) == {1}, reads


class _ShapeBackend:
    """Non-empty typed data for every resolver payload shape, so the
    fingerprint exercises its values branch, its rows branch, its
    feature-attribute branch AND the frozen containers — exactly the
    combination the Turin regression slipped through."""

    class _Row:
        def __init__(self, rid: str) -> None:
            self.id = rid
            self.feature_id = rid
            self.ingestion_run_id = f"ing-{rid}"
            self.value_numeric = 1.5

    class _Feature:
        def list_current_features(self, *, feature_type_slug, scenario_id):
            return [_ShapeBackend._Row("f1"), _ShapeBackend._Row("f2")]

        def list_current_feature_attribute(
            self, *, feature_type_slug, attribute_key, scenario_id
        ):
            return {"f1": 0.25, "f2": None}

    class _Observation:
        def list_current_values(
            self, *, attribute_key, feature_type_slug, scenario_id, include_nulls
        ):
            return {"f1": 10.0, "f2": 20.0}

        def list_current_observations(
            self, *, attribute_key, feature_type_slug, scenario_id
        ):
            return [_ShapeBackend._Row("o1")]

    def __init__(self) -> None:
        self.feature = self._Feature()
        self.observation = self._Observation()


def test_fingerprint_is_identical_with_and_without_the_cache() -> None:
    """THE regression test for the frozen-payload fingerprint bug: with the
    old MappingProxyType freeze this raises AttributeError before it can even
    compare digests. The cache may never change a fingerprint — otherwise it
    either crashes resolution or silently invalidates every cached result."""
    from ghsci.indicators._input_fingerprint import compute_input_fingerprint
    from ghsci.indicators._input_resolver import InputResolver
    from ghsci.indicators.idl import (
        FeatureAttributeInput,
        FeatureInput,
        ObservationInput,
    )

    class _Spec:
        slug = "shape-parity"
        version = "1"
        implementation_ref = "ghsci.indicators.builtins.city_profile:intersection_count"
        inputs = {
            "features": FeatureInput(feature_type_slug="sample_point"),
            "values": ObservationInput(
                attribute_key="green_share",
                feature_type_slug="custom_area",
                projection="values",
            ),
            "obs_rows": ObservationInput(
                attribute_key="headway",
                feature_type_slug="pt_stop",
            ),
            "attr": FeatureAttributeInput(
                feature_type_slug="grid_cell",
                attribute_key="analysis_region_overlap_fraction",
            ),
        }

    spec = _Spec()
    cached = InputResolver(
        _ShapeBackend(), registry=None, input_cache=RunScopedInputCache()
    ).resolve(spec, scenario_id=None)  # type: ignore[arg-type]
    uncached = InputResolver(_ShapeBackend(), registry=None).resolve(
        spec, scenario_id=None
    )  # type: ignore[arg-type]

    spec.scientific_resources = ()
    digest_cached = compute_input_fingerprint(spec, {}, cached, None, None)  # type: ignore[arg-type]
    digest_uncached = compute_input_fingerprint(spec, {}, uncached, None, None)  # type: ignore[arg-type]
    assert digest_cached == digest_uncached
