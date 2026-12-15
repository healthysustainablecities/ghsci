"""The structural reuse key: conservative fallbacks + faithful change signals.

The key may only ever produce two outcomes: the SAME key for genuinely
unchanged inputs, or a DIFFERENT key / ``None`` for anything else. A false
stable key serves stale science, so every ambiguous shape must fall back
(``None``) and every mutation class must move the key.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators._reuse_key import compute_reuse_key
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    FeatureInput,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci.storage.ids import ScenarioId

pytestmark = pytest.mark.unit


class _Backend:
    """Digest stubs keyed off mutable state so tests can 'mutate' one class."""

    def __init__(self) -> None:
        self.state = {
            "features": "10|aaa",
            "attr": "10|bbb",
            "obs_values": "10|ccc",
            "obs_rows": "10|ddd",
            "layer": "fff",
            "rels": "20|eee",
            "upstream": ("rs-1", "fp-1"),
        }
        self.digest_calls: list[str] = []
        backend = self

        class _Feature:
            def digest_current_features(self, *, feature_type_slug):
                backend.digest_calls.append(f"features:{feature_type_slug}")
                return backend.state["features"]

            def digest_current_feature_attribute(
                self, *, feature_type_slug, attribute_key
            ):
                backend.digest_calls.append(f"attr:{attribute_key}")
                return backend.state["attr"]

        class _Observation:
            def digest_current_values(
                self, *, attribute_key, feature_type_slug, include_nulls
            ):
                backend.digest_calls.append(f"obs_values:{attribute_key}")
                return backend.state["obs_values"]

            def digest_current_observations(self, *, attribute_key, feature_type_slug):
                backend.digest_calls.append(f"obs_rows:{attribute_key}")
                return backend.state["obs_rows"]

        class _Relationship:
            def digest_current_relationship_lineage(
                self, *, relationship_kind, child_type_slug
            ):
                backend.digest_calls.append(f"rels:{child_type_slug}")
                return backend.state["rels"]

        class _IndicatorResult:
            def find_latest_succeeded_result_set(
                self, *, indicator_slug, scenario_id, network_mode
            ):
                pair = backend.state["upstream"]
                if pair is None:
                    return None

                class _RS:
                    id = pair[0]
                    input_fingerprint = pair[1]
                    lineage_json = backend.state.get("upstream_lineage", {})

                return _RS()

        class _GridLayers:
            def digest(self, key):
                backend.digest_calls.append(f"layer:{key}")
                return backend.state["layer"]

        self.feature = _Feature()
        self.grid_layers = _GridLayers()
        self.observation = _Observation()
        self.feature_relationship = _Relationship()
        self.indicator_result = _IndicatorResult()


class _UpstreamSpec:
    result_grain = "sample_point"


class _UpstreamKernel:
    __indicator_spec__ = _UpstreamSpec()


class _Registry:
    def get(self, slug: str) -> Any:
        return _UpstreamKernel()


def _spec(inputs: dict[str, Any]) -> Any:
    class _Spec:
        slug = "reuse-test"
        version = "1"
        scientific_resources = ()
        implementation_ref = "ghsci.indicators.builtins.city_profile:intersection_count"

    spec = _Spec()
    spec.inputs = inputs
    return spec


_FULL_SPEC_INPUTS = {
    "points": FeatureInput(feature_type_slug="sample_point"),
    "pop_values": ObservationInput(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
        projection="values",
    ),
    "heat": ObservationInput(
        attribute_key="lst_c", feature_type_slug="grid_cell", projection="values"
    ),
    "headway": ObservationInput(attribute_key="headway", feature_type_slug="pt_stop"),
    "overlap": FeatureAttributeInput(
        feature_type_slug="grid_cell",
        attribute_key="analysis_region_overlap_fraction",
    ),
    "upstream": IndicatorResultInput(dependency_indicator_slug="population_per_sqkm"),
}


def _key(backend: _Backend, **kwargs: Any) -> str | None:
    return compute_reuse_key(
        _spec(dict(_FULL_SPEC_INPUTS)),
        {"p": 1},
        backend=backend,
        registry=_Registry(),
        scenario_id=kwargs.get("scenario_id"),
        network_mode=kwargs.get("network_mode", "walk"),
        unavailable_upstreams=kwargs.get("unavailable"),
        input_cache=kwargs.get("input_cache"),
    )


def test_unchanged_state_gives_a_stable_key() -> None:
    backend = _Backend()
    assert _key(backend) == _key(backend)


@pytest.mark.parametrize(
    "mutation",
    ["features", "attr", "obs_values", "obs_rows", "layer", "upstream"],
)
def test_every_mutation_class_moves_the_key(mutation: str) -> None:
    backend = _Backend()
    before = _key(backend)
    if mutation == "upstream":
        backend.state["upstream"] = ("rs-2", "fp-2")
    else:
        backend.state[mutation] = "11|CHANGED"
    assert _key(backend) != before


def test_an_upstream_recomputed_to_the_same_values_keeps_the_key() -> None:
    """Early cutoff: a new upstream set (new id, new fingerprint, so its own
    code changed) that stored the same values keys its consumer as before; one
    that stored other values does not."""
    backend = _Backend()
    backend.state["upstream_lineage"] = {"values_sha256": "v-1"}
    before = _key(backend)
    backend.state["upstream"] = ("rs-2", "fp-2")
    assert _key(backend) == before
    backend.state["upstream_lineage"] = {"values_sha256": "v-2"}
    assert _key(backend) != before


def test_params_and_network_mode_move_the_key() -> None:
    backend = _Backend()
    base = _key(backend)
    assert base != _key(backend, network_mode="cycle")
    other_params = compute_reuse_key(
        _spec(dict(_FULL_SPEC_INPUTS)),
        {"p": 2},
        backend=backend,
        registry=_Registry(),
        scenario_id=None,
        network_mode="walk",
    )
    assert base != other_params


def test_scenario_runs_fall_back_to_full_resolution() -> None:
    assert _key(_Backend(), scenario_id=ScenarioId(uuid4())) is None


def test_unknown_input_kind_falls_back() -> None:
    class _Exotic:
        input_kind = "asset"

    spec = _spec({"weird": _Exotic()})
    assert (
        compute_reuse_key(
            spec,
            {},
            backend=_Backend(),
            registry=_Registry(),
            scenario_id=None,
            network_mode=None,
        )
        is None
    )


def test_digest_errors_fall_back() -> None:
    backend = _Backend()

    def boom(**_kwargs: Any) -> str:
        raise RuntimeError("db exploded")

    backend.feature.digest_current_features = boom  # type: ignore[method-assign]
    assert _key(backend) is None


def test_missing_required_upstream_falls_back_optional_is_encoded() -> None:
    backend = _Backend()
    backend.state["upstream"] = None
    # Required (default) missing upstream → full path owns the error.
    assert _key(backend) is None

    optional = dict(_FULL_SPEC_INPUTS)
    optional["upstream"] = IndicatorResultInput(
        dependency_indicator_slug="population_per_sqkm", required=False
    )
    spec = _spec(optional)
    absent = compute_reuse_key(
        spec,
        {},
        backend=backend,
        registry=_Registry(),
        scenario_id=None,
        network_mode=None,
    )
    assert absent is not None
    unavailable = compute_reuse_key(
        spec,
        {},
        backend=backend,
        registry=_Registry(),
        scenario_id=None,
        network_mode=None,
        unavailable_upstreams={"population_per_sqkm"},
    )
    assert unavailable is not None
    assert absent != unavailable, "absent vs unavailable must stay distinct"


def _layer_key(backend: _Backend, *, required: bool) -> str | None:
    layer = ObservationInput(
        attribute_key="lst_c",
        feature_type_slug="grid_cell",
        projection="values",
        required=required,
    )
    return compute_reuse_key(
        _spec({"heat": layer}),
        {},
        backend=backend,
        registry=_Registry(),
        scenario_id=None,
        network_mode=None,
    )


def test_a_missing_required_layer_falls_back_an_optional_one_is_encoded() -> None:
    backend = _Backend()
    present = _layer_key(backend, required=False)
    backend.state["layer"] = None
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        # the full path owns the error
        assert _layer_key(backend, required=True) is None
    assert recorder.snapshot().counters == {"reuse_key_bail_grid_layer_unavailable": 1}
    absent = _layer_key(backend, required=False)
    assert absent is not None and absent != present


def test_run_scoped_cache_deduplicates_digest_queries() -> None:
    backend = _Backend()
    cache = RunScopedInputCache()
    first = _key(backend, input_cache=cache)
    calls_after_first = len(backend.digest_calls)
    second = _key(backend, input_cache=cache)
    assert first == second
    assert len(backend.digest_calls) == calls_after_first, (
        "second key derivation must reuse the phase's cached digests"
    )
