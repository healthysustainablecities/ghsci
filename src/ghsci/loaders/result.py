"""Per-loader run result.

The :class:`LoaderRunResult` is the typed outcome of one loader
invocation, keyed by ``integration_role`` and threaded between loaders
as the ``upstreams`` dict (see ``runner.py``). It lives in this leaf
module — not ``runner.py`` — so downstream loaders can import the result
type without pulling in the runner, and not ``types.py`` because it
carries a ``spec: LoaderSpec`` field and ``decorator.py`` already imports
from ``types.py`` (importing ``LoaderSpec`` into ``types.py`` would form a
cycle).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, SkipValidation

from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.decorator import LoaderSpec
from ghsci.loaders.types import CuratedWriteBatch
from ghsci.storage.ids import IngestionRunId


class LazyApplied(Mapping[str, list[Any]]):
    """A reused loader's ``applied``: each kind of row read from canonical state
    the first time a downstream loader asks for it, not when the loader is
    reused.

    Most reuses have no reader at all (a GTFS-only change reuses the grid, and
    the sample points that read it reuse too), and the rows of a city's grid
    and population are the bulk of a reused data preparation's time. Read once,
    then kept: a second reader gets the same list."""

    def __init__(self, loaders: Mapping[str, Callable[[], list[Any]]]) -> None:
        self._loaders = dict(loaders)
        self._rows: dict[str, list[Any]] = {}

    def __getitem__(self, key: str) -> list[Any]:
        if key not in self._rows:
            self._rows[key] = self._loaders[key]()
        return self._rows[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._loaders)

    def __len__(self) -> int:
        return len(self._loaders)


class LoaderRunResult(BaseModel):
    """Per-loader outcome of one runner invocation.

    Pydantic-modeled per the codebase's "typed everywhere" posture
    (see CLAUDE.md "Implementation posture"). ``applied`` carries
    backend-typed row objects; we use ``arbitrary_types_allowed``
    + ``frozen`` so callers can rely on immutability without
    Pydantic reflecting over the row models.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    loader_cls: type
    spec: LoaderSpec
    ingestion_run_id: IngestionRunId
    batch: CuratedWriteBatch | ColumnarCuratedBatch
    # Not validated: a ``LazyApplied`` must not be iterated into a dict here.
    applied: SkipValidation[Mapping[str, list[Any]]]
    standardized_asset: Any | None = None
    """The ``StandardizedAsset`` produced by this loader's ``standardize``
    step, when applicable. Populated for external-fetch loaders so
    derived downstream loaders can read the Standardized parquet via
    DuckDB-spatial / pyogrio without re-deriving the path from a private
    convention. ``None`` for derived loaders (they emit Curated rows
    directly with no Standardized intermediate). Typed as ``Any`` to
    avoid a Pydantic-on-Pydantic field reflection cost — runtime is
    always a ``ghsci.loaders.types.StandardizedAsset``."""

    raw_asset: Any | None = None
    """The ``RawAsset`` produced by this loader's ``fetch_raw`` step,
    when applicable. Populated for external-fetch loaders so derived
    downstream loaders that need the raw bytes (e.g. NetworkLoader
    feeding a validated PBF to OSMnx) can reach them via
    ``upstreams[role].raw_asset.path`` rather than re-deriving the
    content-addressed Raw zone path from a private convention.
    ``None`` for derived loaders (no fetch_raw step). Typed as
    ``Any`` for the same reason as ``standardized_asset`` — runtime
    is always a ``ghsci.loaders.types.RawAsset``."""

    output_identity: str | None = None
    """What this loader stored, as its consumers' reuse keys read it (the
    runner's ``_output_identity``): the digests of its output manifest. ``None``
    when it has none, and its consumers key on ``ingestion_run_id``."""

    params: dict[str, Any] = {}
    """The loader's params as resolved in this apply (after its
    ``resolve_runtime_params``): a consumer reads the file its upstream read, as
    ``CustomAreasLoader`` reads the grid's raster from ``source_path``."""

    source_content_sha256: str | None = None
    """The digest of the loader's source content in this apply
    (``identity.source_content_sha256``); ``None`` for a loader with no source. The
    upstream's ``output_identity`` does not cover it: a grid whose raster's bytes
    changed can store the same rows, so a consumer of those bytes keys on this."""


__all__ = ["LazyApplied", "LoaderRunResult"]
