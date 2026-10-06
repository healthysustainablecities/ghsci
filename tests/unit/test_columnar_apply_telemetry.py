"""Write instrumentation must preserve results, exceptions and transaction scope."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci_server.storage_postgres import columnar_apply as apply

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("failure", [False, True])
def test_stage_spans_preserve_apply_behavior(monkeypatch, failure: bool) -> None:
    connection = object()
    backend = SimpleNamespace(
        project_id="project",
        _connections=SimpleNamespace(
            unit_of_work=lambda: nullcontext(),
            connection=lambda: nullcontext(connection),
        ),
    )
    features, observations, relationships = [object()], [object()], [object()]
    monkeypatch.setattr(
        apply, "_apply_features", Mock(return_value=(["id"], features, False, []))
    )
    monkeypatch.setattr(
        apply, "_retire_dependents_of_retired_features", Mock(return_value=[])
    )
    monkeypatch.setattr(
        apply, "_apply_observations", Mock(return_value=(observations, False))
    )
    writer = Mock(return_value=(relationships, False))
    error = RuntimeError("write failed")
    if failure:
        writer.side_effect = error
    monkeypatch.setattr(apply, "_apply_relationships", writer)
    generations = Mock()
    monkeypatch.setattr(apply, "bump_generations", generations)
    batch = SimpleNamespace(observations=None, relationships=None)
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        if failure:
            with pytest.raises(RuntimeError) as caught:
                apply.apply_columnar_batch(backend, batch)
            assert caught.value is error
            generations.assert_not_called()
        else:
            result = apply.apply_columnar_batch(backend, batch)
            assert result == {
                "features": features,
                "observations": observations,
                "relationships": relationships,
            }
            generations.assert_called_once_with(connection, "project", [])
    assert set(recorder.snapshot().phases) == {
        "persist_curated.features",
        "persist_curated.retire_dependents",
        "persist_curated.observations",
        "persist_curated.relationships",
    }
