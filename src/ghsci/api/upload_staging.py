"""Upload staging and the on-disk preview cache, shared by both previews.

The region preview and the custom-areas preview both read a user-supplied
vector file and memoize the summary. The file is copied into a private staging
directory first (so it cannot change mid-read) and hashed; the hash belongs in
the cache key, so staging happens before the cache lookup.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from ghsci._hashing import sha256_file
from ghsci.api.errors import RegionResolutionError
from ghsci.bundled_data import example_asset_paths, resolve_source_locator
from ghsci.caching import get_cache
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.uploads import (
    ensure_single_file_vector_upload,
    stage_source_file,
    user_uploads_root,
)


@contextmanager
def staged_vector_upload(
    path: str,
    *,
    deployment: Any | None,
    owner_id: str | None,
    field_label: str,
    single_file: Literal["staged", "always"] = "staged",
) -> Iterator[tuple[str, str]]:
    """Yield ``(local_path, content_sha256)`` for a vector file to preview.

    With ``storage.uploads_dir`` set the file is sandboxed to the caller's
    upload tree (or the bundled examples) and copied into a staging directory
    that is removed on exit, normal or error. Without it the path is read in
    place. A dataset of several files is refused where the caller's run refuses
    it: ``single_file="staged"`` (the region's) when staged only, ``"always"``
    (the custom areas') in both branches, before anything is read. Every
    resolution failure is a ``RegionResolutionError``.
    """
    try:
        # ``package://`` bundled-asset locator → absolute path (else unchanged),
        # mirroring the apply path's canonicalization.
        path = str(resolve_source_locator(path))
    except ValueError as exc:
        raise RegionResolutionError(str(exc)) from exc
    storage = getattr(deployment, "storage", None)
    uploads_dir = getattr(storage, "uploads_dir", None)
    staging_root: Path | None = None
    try:
        try:
            if single_file == "always" or uploads_dir is not None:
                ensure_single_file_vector_upload(path, field_label=field_label)
            if uploads_dir is None:
                source_path = Path(path)
                if not source_path.exists():
                    raise RegionResolutionError(
                        f"{field_label} {path!r} does not exist"
                    )
                local_path, content_sha256 = path, sha256_file(source_path)
            else:
                staging_root = Path(tempfile.mkdtemp(prefix="ghsci-preview-"))
                local_path, content_sha256 = stage_source_file(
                    path,
                    # Per-user root (§6.1): previewing a path copied from another
                    # user's tree fails the sandbox here, before any read happens.
                    uploads_dir=user_uploads_root(uploads_dir, owner_id),
                    staging_dir=staging_root,
                    max_size_bytes=getattr(storage, "uploads_max_size_bytes", None),
                    field_label=field_label,
                    # Same exact-file allowlist as the apply path — the bundled
                    # Las Palmas example region lives outside uploads_dir;
                    # without it the preview rejects a region the apply accepts.
                    extra_allowed_paths=example_asset_paths(),
                )
        except UnresolvableConfigError as exc:
            raise RegionResolutionError(str(exc)) from exc
        yield local_path, content_sha256
    finally:
        if staging_root is not None:
            shutil.rmtree(staging_root, ignore_errors=True)


def cached_preview[M: BaseModel](
    namespace: str,
    key: str,
    model: type[M],
    compute: Callable[[], M],
    *,
    deployment: Any | None,
) -> M:
    """Return the cached ``model`` for ``key``, computing and storing on a miss.

    A cached entry that no longer validates (a stale shape) is recomputed.
    """
    cache = get_cache(namespace, deployment)
    cached = cache.get(key)
    if cached is not None:
        try:
            return model.model_validate(cached)
        except Exception:  # noqa: BLE001 — stale shape → recompute
            pass
    result = compute()
    cache.set(key, result.model_dump(mode="json"))
    return result
