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
from ghsci.loaders.builtins.gtfs import GtfsLoader
from ghsci.loaders.decorator import LoaderSpec

_SPEC = LoaderSpec(
    provider="derived",
    integration_role="raster_grid",
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
)
_LOADER = type("_Raster", (), {"__loader_spec__": _SPEC})
_PROJECT, _SOURCE = uuid4(), uuid4()
_RESOLVED = {"provider": "ghsl", "variant": None, "year": 2025, "release": "R2023A"}


def _key(**params: Any) -> str:
    return ingestion_idempotency_key(
        project_id=_PROJECT,
        source_id=_SOURCE,
        loader_cls=_LOADER,
        params={"grid_method": "canonical", "fetch_resolved": _RESOLVED, **params},
        upstream_identities=["r1"],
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


def _gtfs_key(
    feed_paths: list[str], feed_dates: dict[str, Any] | None = None, **params: Any
) -> str:
    return ingestion_idempotency_key(
        project_id=_PROJECT,
        source_id=_SOURCE,
        loader_cls=GtfsLoader,
        params={
            "feed_paths": feed_paths,
            **({"feed_dates": feed_dates} if feed_dates else {}),
            "representative_date": "20260914",
            **params,
        },
        upstream_identities=["r1"],
        source_content_sha256="the bytes, in order",
    )


def test_a_restaged_upload_keeps_its_key() -> None:
    """Review item a: an upload is staged under a new random name on every apply;
    its bytes are in source_content_sha256, so its path must not re-key the run."""
    days = {"representative_date": "20260915"}
    assert _gtfs_key(
        ["/up/staged_a1.zip", "/c/f.zip"], {"/c/f.zip": days}
    ) == _gtfs_key(["/up/staged_b2.zip", "/c/f.zip"], {"/c/f.zip": days})


def test_what_changes_the_result_still_changes_the_key() -> None:
    base = _gtfs_key(
        ["/a.zip", "/b.zip"], {"/b.zip": {"representative_date": "20260915"}}
    )
    assert base != _gtfs_key(
        ["/a.zip", "/b.zip"], {"/a.zip": {"representative_date": "20260915"}}
    )
    assert base != _gtfs_key(
        ["/a.zip", "/b.zip"], {"/b.zip": {"representative_date": "20260916"}}
    )
    assert base != _gtfs_key(
        ["/a.zip"], {"/b.zip": {"representative_date": "20260915"}}
    )
    assert base != _gtfs_key(
        ["/a.zip", "/b.zip"],
        {"/b.zip": {"representative_date": "20260915"}},
        headway_model="legacy",
    )


_FEED = {"provider": "mobilitydatabase", "feed_id": "mdb-2865", "dataset_id": None}


def test_a_fetched_feed_is_keyed_on_the_copy_it_names() -> None:
    """How long the download may take, whether the shared copy is rebuilt and why
    the copy is pinned read no other file, so they leave the key as it was; which
    feed and which copy do not."""
    base = _gtfs_key([], fetch_feeds=[_FEED])
    assert base == _gtfs_key(
        [],
        fetch_feeds=[
            {**_FEED, "timeout_s": 5.0, "force_refetch": True, "pinned_for": "latest"}
        ],
    )
    assert base != _gtfs_key(
        [], fetch_feeds=[{**_FEED, "dataset_id": "mdb-2865-202610140100"}]
    )
    assert base != _gtfs_key([], fetch_feeds=[{**_FEED, "feed_id": "mdb-1"}])
