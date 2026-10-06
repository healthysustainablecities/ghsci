"""The population fetch's request is not part of what a loader's output IS.

``fetch`` (the requested year, the timeout), the cache paths and the country decide
which bytes are downloaded. The bytes are in ``source_content_sha256`` and the
product they resolved to is in ``fetch_resolved``, so both stay in the key while
the request and the plumbing do not. Left in, a project whose target year moved
from 2023 to 2024 (both GHSL epoch 2025), or whose cache root changed, re-keyed
identical data and rewrote every observation.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from ghsci.loaders._ingestion import ingestion_idempotency_key
from ghsci.loaders.decorator import LoaderSpec

_SPEC = LoaderSpec(
    provider="derived",
    integration_role="raster_grid",
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
)
_PROJECT, _SOURCE = uuid4(), uuid4()
_RESOLVED = {"provider": "ghsl", "variant": None, "year": 2025, "release": "R2023A"}


def _key(**params: Any) -> str:
    return ingestion_idempotency_key(
        project_id=_PROJECT,
        source_id=_SOURCE,
        spec=_SPEC,
        params={"grid_method": "canonical", "fetch_resolved": _RESOLVED, **params},
        upstream_ingestion_run_ids=["r1"],
        source_content_sha256="abc",
    )


def test_the_request_and_the_plumbing_do_not_re_key_identical_data() -> None:
    base = _key(
        fetch={"provider": "ghsl", "year": 2023},
        fetch_cache_dir="/srv/a/cache/population",
        fetch_cache_catalog_path="/srv/a/cache/catalog.sqlite",
        fetch_cache_enabled=True,
        fetch_country_alpha2="ES",
    )
    other = _key(
        fetch={"provider": "ghsl", "year": 2024, "force_refetch": True},
        fetch_cache_dir="/srv/b/cache/population",
        fetch_cache_catalog_path="/srv/b/cache/catalog.sqlite",
        fetch_cache_enabled=False,
        fetch_country_alpha2="PT",
    )

    assert base == other


def test_the_product_the_request_resolved_to_still_re_keys() -> None:
    assert _key() != _key(
        fetch_resolved={**_RESOLVED, "year": 2020},  # another epoch: other data
    )
    assert _key() != _key(fetch_resolved={**_RESOLVED, "provider": "worldpop"})


def test_a_param_that_is_not_plumbing_still_re_keys() -> None:
    assert _key() != _key(active_grid_name="g1_mollweide_500m")
