"""Execution must not change an indicator's contract with its transport."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import _input_fingerprint as fingerprints
from ghsci.indicators import indicator_registry
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._ephemeral import is_ephemeral_spec
from ghsci.indicators._input_cache import freeze
from ghsci.indicators._result_writer import to_persisted_batch, to_persisted_rows
from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import FeatureInput, IndicatorResultBatch, IndicatorResultRow
from ghsci.indicators.registry import IndicatorRegistry
from ghsci.indicators.worker import (
    IndicatorWorker,
    _materialize_kernel_output,
    _values_from_kernel_output,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultSetId,
    ProjectId,
)

pytestmark = pytest.mark.unit


def numeric_spec(**overrides: Any) -> IndicatorSpec:
    return IndicatorSpec(
        **{
            "slug": "contract_probe",
            "name": "Contract probe",
            "computation_kind": "direct",
            "implementation_ref": "tests:probe",
            "result_grain": "grid_cell",
            "value_type": "numeric",
            "inputs": {"features": FeatureInput(feature_type_slug="grid_cell")},
            **overrides,
        }
    )


@pytest.mark.parametrize("count", [1, 1024])
@pytest.mark.parametrize("value", [True, False])
def test_boolean_rejected_before_automatic_numeric_coercion(count, value):
    spec = numeric_spec()
    rows, _ = _materialize_kernel_output(
        spec,
        [
            IndicatorResultRow(feature_id=FeatureId(uuid4()), value=value)
            for _ in range(count)
        ],
    )
    with pytest.raises(IndicatorWorkerError, match="boolean"):
        if isinstance(rows, IndicatorResultBatch):
            to_persisted_batch(spec, IndicatorResultSetId(uuid4()), rows)
        else:
            to_persisted_rows(spec, IndicatorResultSetId(uuid4()), rows)


@pytest.mark.parametrize("batch", [False, True])
def test_intermediate_duplicate_ids_fail_instead_of_overwriting(batch):
    fid = FeatureId(uuid4())
    rows = (
        IndicatorResultBatch(feature_ids=[fid, fid], values=[1.0, 99.0])
        if batch
        else [IndicatorResultRow(feature_id=fid, value=v) for v in (1, 99)]
    )
    with pytest.raises(IndicatorWorkerError, match="duplicate|unique"):
        _values_from_kernel_output(numeric_spec(), IndicatorResultSetId(uuid4()), rows)


def test_intermediate_batch_normalizes_feature_identity_before_duplicate_check():
    fid = uuid4()
    batch = IndicatorResultBatch(feature_ids=[fid, str(fid)], values=[1, 2])
    with pytest.raises(IndicatorWorkerError, match="duplicate"):
        _values_from_kernel_output(numeric_spec(), IndicatorResultSetId(uuid4()), batch)


def test_numpy_boolean_identity_is_preserved_in_rows():
    import numpy as np

    row = IndicatorResultRow(feature_id=FeatureId(uuid4()), value=np.bool_(True))
    assert row.value is True
    with pytest.raises(IndicatorWorkerError, match="boolean"):
        to_persisted_rows(numeric_spec(), IndicatorResultSetId(uuid4()), [row])


@pytest.mark.parametrize("kind", ["complex", "datetime", "timedelta"])
def test_batch_conversion_does_not_silently_discard_non_numeric_information(kind):
    import numpy as np

    value = {
        "complex": 1 + 2j,
        "datetime": np.datetime64("2026-01-01"),
        "timedelta": np.timedelta64(3, "D"),
    }[kind]
    with pytest.raises(ValueError):
        IndicatorResultRow(feature_id=FeatureId(uuid4()), value=value)
    for values in ([value], np.asarray([value]), np.asarray([value], dtype=object)):
        with pytest.raises(IndicatorWorkerError):
            to_persisted_batch(
                numeric_spec(),
                IndicatorResultSetId(uuid4()),
                IndicatorResultBatch(feature_ids=[uuid4()], values=values),
            )


def test_empty_injected_artifact_cache_is_retained(tmp_path):
    cache = RunScopedArtifactCache()
    worker = IndicatorWorker(
        project_backend=object(),
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=IndicatorRegistry(),
        scratch_dir=tmp_path,
        artifact_cache=cache,
    )
    assert worker._artifact_cache is cache
    worker._artifact_cache.get_or_compute("probe", "key", lambda: "value")
    cache.clear()
    assert len(worker._artifact_cache) == 0


def test_shared_dict_rejects_in_place_union():
    shared = freeze({"a": 1})
    with pytest.raises(TypeError):
        shared |= {"b": 2}
    assert shared == {"a": 1}


def test_nested_shared_payload_is_read_only():
    shared = freeze({"a": [{"value": 1}]})
    with pytest.raises(TypeError):
        shared["a"][0]["value"] = 2


def test_existing_frozen_dict_does_not_hide_mutable_nested_payloads():
    from ghsci.indicators._input_cache import FrozenDict

    shared = freeze(FrozenDict({"nested": {"value": 1}}))
    with pytest.raises(TypeError):
        shared["nested"]["value"] = 2


def test_cross_family_dependency_changes_identity(monkeypatch):
    spec = indicator_registry.get("grid_sample_point_count").__indicator_spec__
    # Pick a covariate that really imports the accessibility family. Even an
    # unused imported helper is conservatively part of a module's identity.
    target = Path(fingerprints.__file__).parent / "builtins" / "accessibility.py"
    read = Path.read_bytes
    fingerprints._module_source_hash.cache_clear()
    fingerprints._shared_core_hash.cache_clear()
    before = fingerprints.indicator_code_version(spec)
    try:
        monkeypatch.setattr(
            Path,
            "read_bytes",
            lambda p: read(p) + b"\n_probe = 1\n" if p == target else read(p),
        )
        fingerprints._module_source_hash.cache_clear()
        fingerprints._shared_core_hash.cache_clear()
        assert fingerprints.indicator_code_version(spec) != before
    finally:
        fingerprints._module_source_hash.cache_clear()
        fingerprints._shared_core_hash.cache_clear()


def test_builtin_facade_import_does_not_hide_the_defining_family(monkeypatch):
    root = Path(fingerprints.__file__).parent / "builtins"
    consumer = root / "access_scores.py"
    producer = root / "city_profile.py"
    read = Path.read_bytes
    changed = False

    def source(path):
        data = read(path)
        if path == consumer:
            # A function named through the package rather than its defining module
            # (the package re-exports none today; the probe is source text only).
            return (
                data
                + b"\nfrom ghsci.indicators.builtins import compute_grid_area_sqkm\n"
            )
        if path == producer and changed:
            return data + b"\n_probe = 1\n"
        return data

    monkeypatch.setattr(Path, "read_bytes", source)
    spec = indicator_registry.get_spec("sp_access_convenience_score")
    fingerprints._module_source_hash.cache_clear()
    fingerprints._shared_core_hash.cache_clear()
    try:
        before = fingerprints.indicator_code_version(spec)
        changed = True
        fingerprints._module_source_hash.cache_clear()
        fingerprints._shared_core_hash.cache_clear()
        assert fingerprints.indicator_code_version(spec) != before
    finally:
        fingerprints._module_source_hash.cache_clear()
        fingerprints._shared_core_hash.cache_clear()


@pytest.mark.parametrize(
    "option", [{"filters": {"name": "selected"}}, {"cardinality": "one"}]
)
def test_unsupported_input_options_fail_at_definition(option):
    with pytest.raises(ValueError, match="filters|cardinality"):
        numeric_spec(
            inputs={"features": FeatureInput(feature_type_slug="grid_cell", **option)}
        )


def test_resource_bytes_change_identity_without_a_code_edit(monkeypatch):
    spec = indicator_registry.get_spec("all_cities_walkability_above_median")
    unrelated = indicator_registry.get_spec("population_per_sqkm")
    assert spec.scientific_resources
    before = fingerprints.indicator_code_version(spec)
    other = fingerprints.indicator_code_version(unrelated)
    original = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda p: (
            original(p) + b"\n# changed\n"
            if p.name == "walkability_benchmark_25city.yaml"
            else original(p)
        ),
    )
    assert fingerprints.indicator_code_version(spec) != before
    assert fingerprints.indicator_code_version(unrelated) == other


def test_resource_identity_reaches_both_reuse_paths(monkeypatch):
    from ghsci.indicators._reuse_key import compute_reuse_key
    from tests.unit.test_reuse_key import _FULL_SPEC_INPUTS, _Backend, _Registry

    spec = numeric_spec(
        computation_kind="composite",
        inputs=_FULL_SPEC_INPUTS,
        scientific_resources=("ghsci.loaders.data:walkability_benchmark_25city.yaml",),
    )
    backend = _Backend()

    def structural():
        return compute_reuse_key(
            spec,
            {},
            backend=backend,
            registry=_Registry(),
            scenario_id=None,
            network_mode=None,
        )

    before = structural()
    assert before is not None
    detailed = fingerprints.compute_input_fingerprint(spec, {}, {}, None)
    original = Path.read_bytes
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda p: (
            original(p) + b"\n# new reference\n"
            if p.name == "walkability_benchmark_25city.yaml"
            else original(p)
        ),
    )
    assert structural() != before
    assert fingerprints.compute_input_fingerprint(spec, {}, {}, None) != detailed


@pytest.mark.parametrize("value_type", ["numeric", "integer"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_invalid_numeric_values_fail_in_row_and_batch_transports(value_type, value):
    spec = numeric_spec(value_type=value_type)
    fid, rsid = FeatureId(uuid4()), IndicatorResultSetId(uuid4())
    row = IndicatorResultRow(feature_id=fid, value=value)
    for output in ([row], IndicatorResultBatch(feature_ids=[fid], values=[value])):
        with pytest.raises(IndicatorWorkerError):
            _values_from_kernel_output(spec, rsid, output)


def test_explicit_batch_metadata_and_null_mask_are_validated():
    with pytest.raises(ValueError, match="quality_flag|literal"):
        IndicatorResultBatch(feature_ids=[], values=[], quality_flag="not-a-flag")
    with pytest.raises(ValueError, match="boolean mask"):
        IndicatorResultBatch(feature_ids=[uuid4()], values=[1], nulls=["false"])
    with pytest.raises(ValueError, match="valid number"):
        IndicatorResultBatch(feature_ids=[], values=[], confidence="not-numeric")
    # Ignored null placeholders need not be valid numeric values.
    batch = IndicatorResultBatch(
        feature_ids=[FeatureId(uuid4())], values=[True], nulls=[True]
    )
    values, flags = _values_from_kernel_output(
        numeric_spec(), IndicatorResultSetId(uuid4()), batch
    )
    assert (list(values.values()), flags) == ([None], {})


def test_missing_scientific_resource_fails_closed():
    with pytest.raises(FileNotFoundError):
        fingerprints.indicator_code_version(
            numeric_spec(
                scientific_resources=("ghsci.loaders.data:missing-reference.yaml",),
            )
        )


@pytest.mark.parametrize(
    "resource", ["/tmp/resource", "ghsci:../secret", "ghsci:/absolute", "ghsci:"]
)
def test_scientific_resources_are_package_relative(resource):
    with pytest.raises(ValueError, match="scientific_resources"):
        numeric_spec(scientific_resources=(resource,))


def test_portal_visibility_does_not_decide_storage(monkeypatch):
    monkeypatch.delenv("GHSCI_PERSIST_SAMPLE_GRAIN", raising=False)
    # A new non-portal boolean indicator is persisted, not rejected at runtime.
    assert not is_ephemeral_spec(numeric_spec(result_grain="poi", value_type="boolean"))
    assert is_ephemeral_spec(numeric_spec(result_storage="intermediate"))
    with pytest.raises(ValueError, match="numeric/integer"):
        numeric_spec(value_type="boolean", result_storage="intermediate")


def test_worker_freezes_operator_storage_override(tmp_path, monkeypatch):
    monkeypatch.setenv("GHSCI_PERSIST_SAMPLE_GRAIN", "true")
    worker = IndicatorWorker(
        project_backend=object(),
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=IndicatorRegistry(),
        scratch_dir=tmp_path,
    )
    monkeypatch.setenv("GHSCI_PERSIST_SAMPLE_GRAIN", "false")
    assert not is_ephemeral_spec(
        numeric_spec(result_storage="intermediate"),
        persist_intermediates=worker.persist_intermediates,
    )


def test_intermediate_scenario_validation_uses_effective_feature_ids(tmp_path):
    from ghsci.storage.errors import NotFoundError
    from ghsci.storage.ids import ScenarioId

    added = FeatureId(uuid4())
    backend = SimpleNamespace(
        feature=SimpleNamespace(list_current_feature_ids=lambda **kwargs: [added])
    )
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=IndicatorRegistry(),
        scratch_dir=tmp_path,
    )
    scenario = ScenarioId(uuid4())
    worker._validate_intermediate_features(
        numeric_spec(), {added: 1}, scenario_id=scenario
    )
    with pytest.raises(NotFoundError):
        worker._validate_intermediate_features(
            numeric_spec(), {FeatureId(uuid4()): 1}, scenario_id=scenario
        )


def test_cached_projection_and_nested_row_attributes_are_read_only():
    import numpy as np
    from pydantic import BaseModel, ConfigDict

    from ghsci.storage.ids import IngestionRunId
    from ghsci.storage.interfaces.feature import PointFeatures, SpatialFeature

    fid, run = FeatureId(uuid4()), IngestionRunId(uuid4())
    spatial = freeze(SpatialFeature(fid, run, "poi", "", {"nested": {"n": 1}}))
    assert spatial.id == fid
    with pytest.raises(TypeError):
        spatial.attributes_json["nested"]["n"] = 2
    points = freeze(
        PointFeatures([fid], [run], np.array([1.0]), np.array([2.0]), {"name": ["a"]})
    )
    with pytest.raises(ValueError, match="read-only"):
        points.x[0] = 3
    with pytest.raises(TypeError):
        points.attributes["name"][0] = "b"

    class Row(BaseModel):
        model_config = ConfigDict(frozen=True)
        attributes_json: dict[str, Any]

    row = freeze(Row(attributes_json={"nested": {"n": 1}}))
    with pytest.raises(TypeError):
        row.attributes_json["nested"]["n"] = 2


def test_freezing_relationship_projections_preserves_their_named_fields():
    from ghsci.storage.ids import IngestionRunId, RelationshipId
    from ghsci.storage.interfaces.feature_relationship import RelationshipLineage

    edge = RelationshipLineage(
        RelationshipId(uuid4()),
        IngestionRunId(uuid4()),
        FeatureId(uuid4()),
        FeatureId(uuid4()),
    )
    frozen = freeze([edge])
    assert frozen[0] is edge
    assert frozen[0].child_feature_id == edge.child_feature_id
    assert frozen[0].parent_feature_id == edge.parent_feature_id


def test_phase_feature_validation_shares_proofs_but_checks_unknown_ids(tmp_path):
    from ghsci.indicators._input_cache import RunScopedInputCache
    from ghsci.storage.errors import NotFoundError

    current, historical = FeatureId(uuid4()), FeatureId(uuid4())
    reads = []
    fallbacks = []

    def identities(**kwargs):
        reads.append(kwargs)
        return [current]

    def validate(ids):
        fallbacks.append(set(ids))
        if set(ids) - {current, historical}:
            raise NotFoundError("unknown feature_id")

    backend = SimpleNamespace(
        feature=SimpleNamespace(list_current_feature_ids=identities),
        indicator_result=SimpleNamespace(validate_feature_ids=validate),
    )
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        registry=IndicatorRegistry(),
        scratch_dir=tmp_path,
        input_cache=RunScopedInputCache(),
    )
    for _ in range(3):
        worker._validate_intermediate_features(
            numeric_spec(), {current: 1}, scenario_id=None
        )
    assert len(reads) == 1
    assert not fallbacks
    worker._validate_intermediate_features(
        numeric_spec(), {historical: 1}, scenario_id=None
    )
    assert fallbacks == [{historical}]
    with pytest.raises(NotFoundError):
        worker._validate_intermediate_features(
            numeric_spec(), {FeatureId(uuid4()): 1}, scenario_id=None
        )


@pytest.mark.parametrize("persist", [False, True])
def test_retention_uses_phase_policy_not_a_changed_environment(monkeypatch, persist):
    from ghsci.orchestration import Orchestrator

    monkeypatch.setenv("GHSCI_PERSIST_SAMPLE_GRAIN", "false" if persist else "true")
    calls = []

    def prune(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(superseded_sets_deleted=0, ephemeral_rows_deleted=0)

    owner = SimpleNamespace(
        _project=SimpleNamespace(
            indicator_result=SimpleNamespace(prune_result_history=prune)
        )
    )
    Orchestrator._prune_superseded_results(owner, persist_intermediates=persist)
    assert bool(calls[0]["ephemeral_slugs_to_grain"]) is not persist
