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
_LOADER = type("_Gtfs", (), {"__loader_spec__": _SPEC})
_PARAMS = {"feed_paths": ["/cache/f.zip"], "representative_date": "20240117"}


_PROJECT, _SOURCE = uuid4(), uuid4()


def _key(**params: Any) -> str:
    return ingestion_idempotency_key(
        project_id=_PROJECT,
        source_id=_SOURCE,
        loader_cls=_LOADER,
        params={**_PARAMS, **params},
        upstream_identities=["r1"],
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
        loader_cls=_LOADER,
        source_id=_SOURCE,
        params={**_PARAMS, "transitland_api_key": "secret"},
        upstream_identities=[],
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


# --- A pasted link's key (plan GTFS-5) -------------------------------------------


def test_a_link_key_never_changes_the_reuse_key_nor_is_stored() -> None:
    """The key a link needs travels beside the link, as a credential: the link's
    reuse key is the link's, and the stored run never holds it."""
    assert _key() == _key(link_queries={"link-1": "api_key=s3cr3t"})
    # How long a link may take to download says how, not what, is read.
    assert (
        _key() == _key(fetch_link_deadline_s=600.0) == _key(fetch_link_deadline_s=5.0)
    )
    stored: dict[str, Any] = {}

    class _Runs:
        def start_ingestion_run(self, **kwargs: Any) -> object:
            stored.update(kwargs)
            return object()

    backend = type("Backend", (), {"ingestion_run": _Runs()})()
    IngestionRunLifecycle(
        backend=backend,
        project_id=_PROJECT,
        code_version="v",
        phase_run_id=uuid4(),
        config_snapshot_id=uuid4(),
    ).open_or_reuse(
        loader_cls=_LOADER,
        source_id=_SOURCE,
        params={**_PARAMS, "link_queries": {"link-1": "api_key=s3cr3t"}},
        upstream_identities=[],
        source_content_sha256="abc",
    )
    assert "s3cr3t" not in str(stored["parameters_json"])


def test_without_a_link_key_the_loader_params_are_dumped_as_before() -> None:
    from ghsci.loaders.builtins.gtfs import GtfsLoaderParams

    dumped = GtfsLoaderParams(
        feature_type_id="ft", feed_paths=["/f.zip"], representative_date="20240117"
    ).model_dump(mode="json")
    assert "link_queries" not in dumped and "fetch_link_deadline_s" not in dumped
    keyed = GtfsLoaderParams(
        feature_type_id="ft",
        feed_paths=["/f.zip"],
        representative_date="20240117",
        link_queries={"link-1": "k=v"},
        fetch_link_deadline_s=600.0,
    ).model_dump(mode="json")
    assert keyed["link_queries"] == {"link-1": "k=v"}


def test_a_run_downloads_links_within_a_deadline_by_default() -> None:
    from ghsci.settings.deployment import GtfsSettings

    assert GtfsSettings().link_download_deadline_s == 600.0
    assert (
        DeploymentConfig.model_validate(
            {"gtfs": {"link_download_deadline_s": 120}}
        ).gtfs.link_download_deadline_s
        == 120.0
    )
