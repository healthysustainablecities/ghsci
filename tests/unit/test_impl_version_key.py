"""``LoaderSpec.impl_version`` → ingestion idempotency key contract (plan D2).

Three properties, in order of what they protect:

1. **Inertness** — the default ``impl_version="1"`` must not perturb any
   existing key: the field participates in the hash only when bumped, so this
   code change alone re-keys nothing.
2. **Re-key on bump** — a bumped ``impl_version`` yields a different key for
   otherwise-identical inputs, so the runner's no-op manifest reuse cannot
   rehydrate a generation produced by older emit semantics.
3. **Distinct bumps stay distinct** — "2" vs "3" differ.
"""

from __future__ import annotations

from uuid import uuid4

from ghsci.loaders._ingestion import ingestion_idempotency_key
from ghsci.loaders.decorator import LoaderSpec


def _spec(impl_version: str = "1") -> LoaderSpec:
    return LoaderSpec(
        provider="derived",
        integration_role="raster_grid",
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        impl_version=impl_version,
    )


def _loader(spec: LoaderSpec) -> type:
    return type("_Loader", (), {"__loader_spec__": spec})


def _key(spec: LoaderSpec) -> str:
    return ingestion_idempotency_key(
        project_id=_PROJECT,
        source_id=_SOURCE,
        loader_cls=_loader(spec),
        params={"a": 1},
        upstream_identities=["r1"],
        source_content_sha256=None,
    )


_PROJECT = uuid4()
_SOURCE = uuid4()


def test_default_impl_version_leaves_key_unchanged() -> None:
    """The key with the default must equal the key computed exactly as before
    the field existed (guarded by rebuilding the digest without it)."""
    from ghsci._hashing import tagged_digest
    from ghsci.loaders._ingestion import loader_code_version

    spec = _spec("1")
    legacy = tagged_digest(
        "ingestion_run",
        str(_PROJECT),
        str(_SOURCE),
        spec.integration_role,
        spec.transformation_steps,
        loader_code_version(_loader(spec)),
        {"a": 1},
        ["r1"],
        "",
        "",
    )
    assert _key(spec) == legacy


def test_bumped_impl_version_rekeys() -> None:
    assert _key(_spec("1")) != _key(_spec("2"))


def test_distinct_bumps_are_distinct() -> None:
    assert _key(_spec("2")) != _key(_spec("3"))


def test_spec_default_is_one() -> None:
    assert _spec().impl_version == "1"
