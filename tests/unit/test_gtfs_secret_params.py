"""The Transitland key is a credential: masked, never hashed, never stored.

It used to reach ``ingestion_run.parameters_json`` verbatim through the GTFS
loader's params, and to change every GTFS project's reuse key with it.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from ghsci.loaders._ingestion import IngestionRunLifecycle, ingestion_idempotency_key
from ghsci.loaders.decorator import LoaderSpec
from ghsci.settings import DeploymentConfig

_SPEC = LoaderSpec(
    provider="derived",
    integration_role="gtfs",
    transformation_steps=["derive"],
    standardized_contract="gtfs_v1",
)
_PARAMS = {"feed_paths": ["/cache/f.zip"], "representative_date": "20240117"}


_PROJECT, _SOURCE = uuid4(), uuid4()


def _key(**params: Any) -> str:
    return ingestion_idempotency_key(
        project_id=_PROJECT,
        source_id=_SOURCE,
        spec=_SPEC,
        params={**_PARAMS, **params},
        upstream_ingestion_run_ids=["r1"],
        source_content_sha256="abc",
    )


def test_the_key_never_changes_the_reuse_key() -> None:
    assert (
        _key()
        == _key(transitland_api_key="secret")
        == _key(transitland_api_key="other")
    )


def test_the_key_is_not_stored_with_the_ingestion_run() -> None:
    stored: dict[str, Any] = {}

    class _Runs:
        def start_ingestion_run(self, **kwargs: Any) -> object:
            stored.update(kwargs)
            return object()

    backend = type("Backend", (), {"ingestion_run": _Runs()})()
    lifecycle = IngestionRunLifecycle(
        backend=backend,
        project_id=_PROJECT,
        code_version="v",
        phase_run_id=uuid4(),
        config_snapshot_id=uuid4(),
    )
    lifecycle.open_or_reuse(
        spec=_SPEC,
        source_id=_SOURCE,
        params={**_PARAMS, "transitland_api_key": "secret"},
        upstream_ingestion_run_ids=[],
        source_content_sha256="abc",
    )
    assert stored["parameters_json"] == _PARAMS


def test_the_deployment_masks_the_key_except_for_the_worker_transport() -> None:
    key = "tl-4f9c2e"
    config = DeploymentConfig.model_validate({"gtfs": {"transitland_api_key": key}})
    assert key not in config.model_dump_json()
    assert key in config.model_dump_json(context={"reveal_secrets": True})
    assert config.gtfs.transitland_key() == key
    assert DeploymentConfig().gtfs.transitland_key() is None
