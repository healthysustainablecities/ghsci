import json
from pathlib import Path
from typing import Any, Dict

from ghsci.spatial.indicators.context import CacheManager


class _FakeFingerprint:
    def __init__(self, value: str) -> None:
        self.value = value


class _FakeLayer:
    def __init__(self, fingerprint_value: str) -> None:
        self._fp = _FakeFingerprint(fingerprint_value)

    def fingerprint(self) -> _FakeFingerprint:
        return self._fp


def _build_cache_manager(tmp_path: Path) -> CacheManager:
    artifacts_dir = tmp_path / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    return CacheManager(artifacts_dir=artifacts_dir, indicator_id="test_indicator")


def test_intermediate_key_layer_only_inputs(tmp_path: Path) -> None:
    cm = _build_cache_manager(tmp_path)

    layer = _FakeLayer("layer-fp-1")
    key1 = cm._intermediate_key(name="foo", inputs={"network": layer}, params={})

    # Changing the fingerprint should change the cache key
    layer._fp = _FakeFingerprint("layer-fp-2")
    key2 = cm._intermediate_key(name="foo", inputs={"network": layer}, params={})

    assert key1 != key2


def test_intermediate_key_primitive_only_inputs(tmp_path: Path) -> None:
    cm = _build_cache_manager(tmp_path)

    inputs: Dict[str, Any] = {"eval_points_key": "sample_points_abc123"}
    key1 = cm._intermediate_key(name="foo", inputs=inputs, params={})
    key2 = cm._intermediate_key(name="foo", inputs=inputs, params={})

    # Deterministic across calls
    assert isinstance(key1, str)
    assert key1 == key2


def test_intermediate_key_mixed_inputs(tmp_path: Path) -> None:
    cm = _build_cache_manager(tmp_path)

    layer = _FakeLayer("layer-fp-1")
    key1 = cm._intermediate_key(
        name="foo",
        inputs={
            "network": layer,
            "eval_points_key": "sample_points_abc123",
        },
        params={},
    )

    # Changing only the primitive part should change the key
    key2 = cm._intermediate_key(
        name="foo",
        inputs={
            "network": layer,
            "eval_points_key": "sample_points_def456",
        },
        params={},
    )

    assert key1 != key2


def test_intermediate_key_complex_structure_input(tmp_path: Path) -> None:
    cm = _build_cache_manager(tmp_path)

    complex_value = {"a": 1, "b": [1, 2, 3], "c": {"nested": True}}
    key1 = cm._intermediate_key(
        name="foo",
        inputs={"config": complex_value},
        params={},
    )
    key2 = cm._intermediate_key(
        name="foo",
        inputs={"config": complex_value},
        params={},
    )

    # Deterministic for nested structures
    assert key1 == key2
