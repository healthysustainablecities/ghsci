"""A stored raster layer: a GeoTIFF an index loader reads, built by a loader of its own.

The pattern is ``NetworkLoader``'s. The file sits in the layer loader's per-project
durable store with a ``meta.json`` that keeps the facts of its build; the loader emits
one small "sentinel" feature that points to the file and repeats those facts, and the
loader that needs the layer names the layer loader as an upstream and reads it back
through :class:`Layer`.

``NetworkLoader`` keeps its own code for this: it filters what of its ``meta.json``
reaches the feature. A raster layer's facts all go on the feature, which is what this
module writes once for every layer loader. A layer is usually one file; one on several
grids (heat's legacy routes: legacy's cells and lattice) keeps a file per grid side by
side, and the sentinel names only the first: the others are found beside it
(:meth:`Layer.file`), so a one-file layer's feature is the same as before.

The sentinel is written from ``meta.json``, so a run that finds the file writes the same
feature as the run that built it: storage recognises an identical feature and nothing
downstream is re-keyed. Every attribute is therefore in the form JSON gives back.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from shapely.geometry.base import BaseGeometry

from ghsci.loaders import _artifact_cache as ac
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

if TYPE_CHECKING:
    from ghsci.imagery.ee_emulation import Layer as Layer_

META_NAME = "meta.json"
#: What a sentinel says of the file when there is none (no scene was found).
NO_LAYER: dict[str, Any] = {
    "path": None,
    "grid": None,
    "layer_key": None,
    "size_bytes": None,
}


def build_layer(
    ctx: LoaderContext,
    *,
    namespace: str,
    key: str,
    tifs: tuple[str, ...],
    bands: list[str],
    grid: dict[str, Any],
    scene_ids: list[str],
    build: Callable[[Path], dict[str, Any]],
    artifact_kind: str,
    producer: str,
    producer_version: str,
    input_manifest: dict[str, Any],
) -> ac.CacheBuildResult:
    """``tifs`` under ``key`` in the loader's durable store, built once.

    ``bands`` (in file order), ``grid`` and ``scene_ids`` are known before the build;
    ``build`` writes every file into the folder it is given and returns what only a
    build knows. All of it goes into ``meta.json`` beside the files, with the key and
    the files' size.
    """
    meta = {"bands": bands, "grid": grid, "layer_key": key, "scene_ids": scene_ids}
    # before the build, not after it: a fact JSON cannot hold would otherwise cost a
    # whole composite on every run
    json.dumps(meta)

    def with_meta(staging: Path) -> None:
        facts = build(staging)
        size = sum((staging / tif).stat().st_size for tif in tifs)
        (staging / META_NAME).write_text(
            json.dumps(meta | facts | {"size_bytes": size}, indent=2)
        )

    return ac.get_or_build_cached(
        ctx,
        ac.durable_base(ctx, namespace, tier=2) / key[:16],
        [*tifs, META_NAME],
        with_meta,
        artifact_key=key,
        artifact_kind=artifact_kind,
        producer=producer,
        producer_version=producer_version,
        input_manifest=input_manifest,
        force=ctx.force_refresh,
    )


def no_scenes(bands: list[str]) -> dict[str, Any]:
    """The run facts of a layer with nothing to build from: what a built layer's
    ``meta.json`` would say of its scenes, so a reader finds the same keys."""
    return {
        "reason": "no_scenes",
        "bands": bands,
        "scene_ids": [],
        "scenes_with_clear_pixels": 0,
    }


def layer_batch(
    ctx: LoaderContext,
    *,
    feature_type_id: FeatureTypeId,
    type_slug: str,
    geometry: BaseGeometry,
    cached: ac.CacheBuildResult | None,
    tifs: tuple[str, ...],
    run: dict[str, Any],
    details: dict[str, Any],
) -> CuratedWriteBatch:
    """All a layer loader writes: its one feature, which says where the file is, what
    it holds and ``run``, the facts of this run (its period, why there is no file);
    and the file itself, when there is one."""
    stored: dict[str, Any] = {}
    if cached is not None:
        stored = json.loads((cached.root_path / META_NAME).read_text())
        stored["path"] = str(cached.root_path / tifs[0])
    sentinel = FeatureWrite(
        id=feature_id_for(feature_type_id, ctx.source_id, type_slug),
        feature_type_id=feature_type_id,
        type_slug=type_slug,
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        geometry_wkb_hex=wkb_hex(geometry),
        name=None,
        source_record_ref=type_slug,
        attributes_json=NO_LAYER | stored | run,
        valid_from=ctx.started_at,
    )
    return CuratedWriteBatch(
        features=[sentinel],
        details_json=details,
        # a reused run never opens them: declared, they survive the run's pruning
        required_artifacts=(
            [ac.required_artifact(cached, [*tifs, META_NAME])]
            if cached is not None
            else []
        ),
    )


@dataclass(frozen=True)
class Layer:
    """A layer as the loader downstream reads it, from the sentinel's attributes."""

    meta: dict[str, Any]

    @classmethod
    def from_upstream(cls, result: LoaderRunResult, type_slug: str) -> Layer:
        found = [
            f for f in result.applied.get("features", []) if f.type_slug == type_slug
        ]
        if len(found) != 1:
            raise ValueError(
                f"{result.spec.integration_role}: expected one {type_slug} feature, "
                f"found {len(found)}"
            )
        return cls(meta=dict(found[0].attributes_json or {}))

    @property
    def path(self) -> Path | None:
        """The file, or ``None`` when the layer loader found nothing to build from."""
        path = self.meta.get("path")
        return Path(path) if path else None

    @property
    def key(self) -> str | None:
        key = self.meta.get("layer_key")
        return str(key) if key else None

    @property
    def period(self) -> list[str]:
        """What the layer stands for in this run: its first day, and the day after
        its last."""
        return list(self.meta["period"])

    @property
    def profile(self) -> dict[str, Any]:
        """Where the file's pixels are: its rasterio profile."""
        import rasterio

        with rasterio.open(self._file()) as src:
            return dict(src.profile)

    def band(self, name: str) -> np.ndarray:
        """The band the layer names ``name``, whatever its place in the file."""
        import rasterio

        with rasterio.open(self._file()) as src:
            return np.asarray(src.read(self.meta["bands"].index(name) + 1))

    def file(self, name: str) -> Path:
        """The layer's file ``name`` (``name.tif``), beside the first one."""
        return self._file().parent / f"{name}.tif"

    def grids(
        self, names: tuple[str, ...] = ("cells", "lattice")
    ) -> dict[str, dict[str, Layer_]]:
        """A layer on legacy's grids (``legacy_grid.write_grids``), back from its
        files: per band, per grid, its values and mask."""
        from ghsci.imagery import legacy_grid

        return legacy_grid.read_files(
            list(self.meta["bands"]), {name: self.file(name) for name in names}
        )

    def count(self, name: str) -> np.ndarray:
        """Clear observations per pixel behind ``name``."""
        return self.band(f"{name}_count")

    def _file(self) -> Path:
        if self.path is None:
            raise ValueError("the layer has no file")
        return self.path


__all__ = [
    "Layer",
    "build_layer",
    "layer_batch",
    "no_scenes",
]
