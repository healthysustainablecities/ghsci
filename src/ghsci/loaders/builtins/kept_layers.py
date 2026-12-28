"""The satellite layers of a saved snapshot, read back instead of made again.

A snapshot keeps the finished layers and not the scenes they came from (ADR 0031), so
a re-run of one (ADR 0033) cannot run the loaders that read scenes. :func:`use_kept`
swaps them in the run's plan:

- the year's NDVI: :class:`KeptNdviYearLoader` puts the kept file where
  ``NdviYearLoader`` would have, and ``GreennessLoader`` measures it as usual;
- urban heat: :class:`KeptUrbanHeatLoader` writes the kept layers of the grid. The
  season and the two composites behind them are not made: nothing else reads them.

A layer the snapshot does not have was not there for its results either, so its
loaders are left out. Neither class is registered: each fills the role of the loader
it stands for, and only a re-run plans it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import shapely
from pydantic import BaseModel, ConfigDict

from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._heat_keys import INPUT_COLUMNS
from ghsci.loaders.builtins._layer_roles import (
    HEAT_SEASON,
    LANDSAT_HOT_SEASON,
    NDVI_YEAR,
    S2_HOT_SEASON,
    LayerParams,
)
from ghsci.loaders.builtins.ndvi_year import BANDS, TIF, NdviYearLoader
from ghsci.loaders.builtins.urban_heat import CELL_KEYS, UrbanHeatLoader, _batch
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext

#: The folder of a snapshot's kept files among the files of the project that runs it.
KEPT_DIR = "kept"
#: The file beside the kept layers that says what they are: per role, the facts its
#: loader needs and the files do not hold.
KEPT_NAME = "layers.json"
URBAN_HEAT = "urban_heat"

#: How far from the middle of its pixel a cell's centre may be, in pixels. A cell's
#: shape is stored in degrees, so its centre moves by millimetres.
_OFF_CENTRE = 0.01


class KeptNdviYearParams(LayerParams):
    folder: str
    """Where the kept ``ndvi.tif`` and ``meta.json`` are."""

    period: tuple[str, str]
    method: str
    scenes_found: int
    """0: no scene was found that year, and there is no file."""


class KeptNdviYearLoader:
    """The year's NDVI as the snapshot keeps it."""

    __loader_spec__ = NdviYearLoader.__loader_spec__.model_copy(  # type: ignore[attr-defined]
        update={"parameters_model": KeptNdviYearParams}
    )

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from ghsci.loaders.builtins import _imagery_layers as layers

        p = KeptNdviYearParams.model_validate(ctx.params)
        run: dict[str, Any] = {
            "period": list(p.period),
            "method": p.method,
            "scenes_found": p.scenes_found,
        }
        cached = None
        if p.scenes_found:
            folder = Path(p.folder)
            meta = json.loads((folder / layers.META_NAME).read_text())

            def copy(staging: Path) -> dict[str, Any]:
                shutil.copyfile(folder / TIF, staging / TIF)
                return dict(meta)

            cached = layers.build_layer(
                ctx,
                namespace=NDVI_YEAR,
                key=meta["layer_key"],
                tifs=(TIF,),
                bands=meta["bands"],
                grid=meta["grid"],
                scene_ids=meta["scene_ids"],
                build=copy,
                artifact_kind="sentinel2_annual_ndvi",
                producer="ghsci.loaders.kept_layers",
                producer_version="1",
                input_manifest={"method": p.method, "kept": True},
            )
        else:
            run |= layers.no_scenes(BANDS)
        return layers.layer_batch(
            ctx,
            feature_type_id=p.feature_type_id,
            type_slug=NDVI_YEAR,
            geometry=_upstreams.region_polygon(
                upstreams["region"],
                p.acquisition_region_record_ref,
                loader_name="KeptNdviYearLoader",
            ),
            cached=cached,
            tifs=(TIF,),
            run=run,
            details={"method": p.method, "scenes_found": p.scenes_found, "kept": True},
        )


class KeptUrbanHeatParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    folder: str
    """Where the kept layers are, one ``<key>.tif`` each."""

    region_record_ref: str = "project_region"
    hot_season: tuple[str, str]


class KeptUrbanHeatLoader:
    """The heat layers as the snapshot keeps them, on the same grid."""

    __loader_spec__ = UrbanHeatLoader.__loader_spec__.model_copy(  # type: ignore[attr-defined]
        update={
            "parameters_model": KeptUrbanHeatParams,
            "upstream_loaders": ["region", "raster_grid"],
        }
    )

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        p = KeptUrbanHeatParams.model_validate(ctx.params)
        cells = _upstreams.grid_cells(upstreams["raster_grid"])
        centres = shapely.centroid(
            [_upstreams.decode_wkb_hex(cell.geometry_wkb_hex) for cell in cells]
        )
        units = dict(INPUT_COLUMNS.values())
        season = list(p.hot_season)
        return _batch(
            ctx,
            _upstreams.region_feature(
                upstreams["region"],
                p.region_record_ref,
                loader_name="KeptUrbanHeatLoader",
            ),
            upstreams,
            {
                key: (units.get(key, "score"), _on_cells(file, centres))
                for key in CELL_KEYS
                if (file := Path(p.folder) / f"{key}.tif").is_file()
            },
            {"kept": True, "hot_season": season},
            season,
        )


def _on_cells(file: Path, centres: np.ndarray) -> np.ndarray:
    """The value of the layer ``file`` on each cell, by its centre (EPSG:4326).

    Raises ``ValueError`` when the layer is of another grid: its values would land on
    the wrong places."""
    import rasterio

    from ghsci.spatial.geo import reproject_many

    with rasterio.open(file) as src:
        value, state = src.read(1), src.read(2)
        points = reproject_many(
            centres, src_crs="EPSG:4326", dst_crs=src.crs.to_string()
        )
        a, _, c, _, e, f = src.transform[:6]  # north-up, as every grid is
    x, y = (shapely.get_x(points) - c) / a, (shapely.get_y(points) - f) / e
    rows, cols = np.floor(y).astype(int), np.floor(x).astype(int)
    off = np.maximum(np.abs(x - cols - 0.5), np.abs(y - rows - 0.5))
    inside = (
        (rows >= 0) & (rows < value.shape[0]) & (cols >= 0) & (cols < value.shape[1])
    )
    if (
        not inside.all()
        or off.max() > _OFF_CENTRE
        or not state[rows, cols].all()
        or np.count_nonzero(state) != len(centres)
    ):
        raise ValueError(
            f"the kept layer {file.name} is of another grid than the project's"
        )
    return np.asarray(value[rows, cols], dtype=np.float64)


def kept_folder(artifact_root: Path) -> Path | None:
    """The snapshot files this project runs from; ``None`` for every project but a
    re-run's. Only the server writes there, so no setting can name it."""
    folder = artifact_root / KEPT_DIR
    return folder if (folder / KEPT_NAME).is_file() else None


def use_kept(
    loader_classes: list[type], params_by_role: dict[str, dict[str, Any]], folder: Path
) -> tuple[list[type], dict[str, dict[str, Any]]]:
    """The plan with the loaders that read scenes swapped for the kept layers of
    ``folder`` (``KEPT_NAME`` and a folder per role)."""
    kept: dict[str, Any] = json.loads((folder / KEPT_NAME).read_text())
    params = dict(params_by_role)
    # The original counters had no revision stamp. Never upgrade a saved run.
    if "gtfs" in params:
        gtfs = dict(params["gtfs"])
        gtfs.pop("service_revision", None)
        if "gtfs" in kept:
            gtfs["service_revision"] = kept["gtfs"]["service_revision"]
        params["gtfs"] = gtfs
    swapped: dict[str, type | None] = dict.fromkeys(
        (HEAT_SEASON, LANDSAT_HOT_SEASON, S2_HOT_SEASON)
    )
    for role, cls, own in (
        (NDVI_YEAR, KeptNdviYearLoader, LayerParams.model_fields),
        (URBAN_HEAT, KeptUrbanHeatLoader, {"region_record_ref": None}),
    ):
        swapped[role] = cls if role in kept else None
        if role in kept:
            params[role] = {
                **{k: v for k, v in params_by_role[role].items() if k in own},
                **kept[role],
                "folder": str(folder / role),
            }
    if swapped[NDVI_YEAR] is None:
        swapped["greenness"] = None
    planned: list[type] = []
    for loader in loader_classes:
        role = loader.__loader_spec__.integration_role  # type: ignore[attr-defined]
        chosen = swapped.get(role, loader)
        if chosen is None:
            params.pop(role, None)
        else:
            planned.append(chosen)
    return planned, params


__all__ = [
    "KEPT_DIR",
    "KEPT_NAME",
    "KeptNdviYearLoader",
    "KeptUrbanHeatLoader",
    "kept_folder",
    "use_kept",
]
