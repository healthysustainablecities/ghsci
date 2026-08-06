"""Build-plane PMTiles materialization and atomic publication.

DuckDB streams each baseline layer to FlatGeobuf; tippecanoe builds the
multi-zoom archive once. The request path then serves immutable archive bytes
instead of rescanning/reprojecting canonical tables for every viewport tile.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.file_asset import FileAssetRow

_log = logging.getLogger("ghsci.spatial.pmtiles")


FeaturePolicy = Literal["complete", "drop_densest"]
"""What a layer is allowed to lose to fit a tile budget.

``complete`` — no feature is DROPPED to fit a tile budget. For ANALYTICAL layers
(population cells, sample points), where a dropped feature is deleted data: the
map stops summing to the canonical total and nothing says so. Costs tile bytes at
low zoom; density is a job for representation (raster overview / aggregation),
not for discarding rows.

Note what ``complete`` does NOT buy, measured on Las Palmas (33,072 cells): it
lifts the feature/byte ceilings, but tippecanoe's tiny-polygon reduction and
Douglas-Peucker still run, so POLYGON layers still lose features once a cell
quantizes below a tile unit — complete from z8 up, then 18,182 at z7, 4,545 at
z6, and a single merged polygon at z0. A layer whose completeness matters must
therefore also declare a ``minzoom`` floor (see ``LayerStyle.minzoom``); below it
the layer is absent rather than silently partial. Points have no such floor,
having no area to reduce.

``drop_densest`` — tippecanoe may discard the densest features to fit. Only for
layers whose low-zoom picture is impressionistic anyway, and never for anything a
choropleth is painted from: at the zoom a city actually fits (z11–z12) this was
showing 6–16% of ``sample_point``, silently.
"""


@dataclass(frozen=True)
class TileBuildSpec:
    type_slug: str
    minzoom: int
    maxzoom: int
    include_observation: str | None = None
    feature_policy: FeaturePolicy = "complete"


DEFAULT_TILE_BUILDS = (
    TileBuildSpec(
        "grid_cell",
        minzoom=0,
        maxzoom=14,
        include_observation="population_total",
        feature_policy="complete",
    ),
    TileBuildSpec("network", minzoom=0, maxzoom=14, feature_policy="drop_densest"),
    # Analytical, like grid_cell: indicator results are painted per sample point, so
    # a dropped point is a missing observation. Under drop_densest the archive held
    # 863 of 33,598 points at z10 and 5,381 at z12 — the zooms a city is viewed at —
    # and only became whole at z14.
    TileBuildSpec("sample_point", minzoom=0, maxzoom=14, feature_policy="complete"),
)


class TippecanoeUnavailableError(RuntimeError):
    """The configured tippecanoe executable cannot be resolved."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _durable_replace(source: Path, destination: Path) -> None:
    """Fsync archive, atomically publish it, then fsync its directory."""
    with source.open("rb") as stream:
        os.fsync(stream.fileno())
    os.replace(source, destination)
    directory_fd = os.open(destination.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _tippecanoe_command(
    *,
    executable: str,
    source: Path,
    output: Path,
    spec: TileBuildSpec,
) -> list[str]:
    command = [
        executable,
        "--force",
        f"--output={output}",
        f"--layer={spec.type_slug}",
        f"--minimum-zoom={spec.minzoom}",
        f"--maximum-zoom={spec.maxzoom}",
        "--read-parallel",
        "--generate-ids",
    ]
    if spec.feature_policy == "drop_densest":
        command.extend(
            [
                "--drop-densest-as-needed",
                "--extend-zooms-if-still-dropping",
            ]
        )
    else:
        # THREE separate mechanisms drop features, and "complete" has to disarm all
        # of them — disarming only the obvious one is how `sample_point` shipped a
        # map showing 863 of 33,598 points at z10 while flagged complete.
        #
        # 1+2. tippecanoe enforces a 500 KB / 200k-feature per-tile ceiling and
        #      discards features to stay under it whether or not
        #      --drop-densest-as-needed is passed.
        # 3.   Independently of any ceiling, it thins POINTS by --drop-rate (default
        #      2.5) at every zoom below basezoom, purely to keep dot density
        #      readable. That is a cartographic default, not a budget, so no amount
        #      of ceiling-lifting touches it. Measured on 33,598 points: 33,598 at
        #      z14 then 13,450 / 5,381 / 2,154 / 863 at z13..z10 — each step the
        #      previous divided by 2.5. --drop-rate=1 keeps every feature at every
        #      zoom (verified: same input rebuilds to 33,598 at z10, z12 and z14).
        command.extend(["--no-feature-limit", "--no-tile-size-limit", "--drop-rate=1"])
    command.append(str(source))
    return command


def materialize_pmtiles(
    *,
    project_backend: ProjectBackend,
    artifact_root: Path,
    data_generation: str,
    tippecanoe_path: str = "tippecanoe",
    timeout_s: int = 600,
    specs: tuple[TileBuildSpec, ...] = DEFAULT_TILE_BUILDS,
) -> list[FileAssetRow]:
    """Build available heavy layers and atomically publish serving assets.

    A failure in one optional layer is logged and leaves the dynamic MVT
    fallback available; successfully published siblings remain usable.
    """
    executable = shutil.which(tippecanoe_path)
    if executable is None:
        raise TippecanoeUnavailableError(
            f"tippecanoe executable not found: {tippecanoe_path!r}"
        )

    generation_dir = artifact_root / "tiles" / data_generation
    generation_dir.mkdir(parents=True, exist_ok=True)
    assets: list[FileAssetRow] = []
    for spec in specs:
        if not project_backend.feature.exists_current_feature_type(spec.type_slug):
            continue
        destination = generation_dir / f"{spec.type_slug}.pmtiles"
        source = generation_dir / f".{spec.type_slug}-{uuid4().hex}.fgb"
        temporary = generation_dir / f".{spec.type_slug}-{uuid4().hex}.pmtiles"
        try:
            if not destination.is_file():
                project_backend.feature.export_layer_flatgeobuf(
                    type_slug=spec.type_slug,
                    output_path=source,
                    include_observation=spec.include_observation,
                )
                completed = subprocess.run(
                    _tippecanoe_command(
                        executable=executable,
                        source=source,
                        output=temporary,
                        spec=spec,
                    ),
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                )
                if completed.returncode != 0:
                    raise RuntimeError(
                        f"tippecanoe failed for {spec.type_slug} "
                        f"(exit {completed.returncode}): "
                        f"{completed.stderr[-2_000:]}"
                    )
                _durable_replace(temporary, destination)

            assets.append(
                project_backend.file_asset.register_file_asset(
                    source_id=None,
                    ingestion_run_id=None,
                    zone="serving",
                    storage_uri=destination.resolve().as_uri(),
                    format="pmtiles",
                    crs="EPSG:3857",
                    sha256=_sha256(destination),
                    size_bytes=destination.stat().st_size,
                    metadata_json={
                        "kind": "vector_tiles",
                        "type_slug": spec.type_slug,
                        "data_generation": data_generation,
                        "minzoom": spec.minzoom,
                        "maxzoom": spec.maxzoom,
                        "builder": "tippecanoe",
                    },
                )
            )
        except Exception:
            _log.exception(
                "PMTiles materialization failed for project %s layer %s; "
                "dynamic MVT fallback remains available",
                project_backend.project_id,
                spec.type_slug,
            )
        finally:
            source.unlink(missing_ok=True)
            temporary.unlink(missing_ok=True)
    return assets


__all__ = [
    "DEFAULT_TILE_BUILDS",
    "FeaturePolicy",
    "TileBuildSpec",
    "TippecanoeUnavailableError",
    "materialize_pmtiles",
]
