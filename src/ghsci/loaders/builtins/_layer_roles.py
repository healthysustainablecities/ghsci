"""What a layer loader and the loader that measures its layer both name.

Kept apart from the layer loaders' own modules, so that the code a measuring loader
depends on does not include how a composite is read: an edit to a scene reader then
re-keys the layer loader alone, and the measuring loader runs again only if the layer
came out different.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ghsci.storage.ids import FeatureTypeId

#: Each layer's integration role, feature type, source slot and durable folder.
NDVI_YEAR = "ndvi_year"
LANDSAT_HOT_SEASON = "landsat_hot_season"
S2_HOT_SEASON = "s2_hot_season"

#: Moves every cached hot-season composite when the way one is built changes, and the
#: climate-zone clip ``UrbanHeatLoader`` keeps beside them.
HOT_SEASON_RECIPE_VERSION = "3"
#: The pixels Sentinel-2 is read at for the hot season: the average each file keeps,
#: the green index's (ADR 0019). Not a setting.
HOT_SEASON_SENTINEL2_RES_M = 40.0


class LayerParams(BaseModel):
    """What every layer loader is told: its feature type and the area it covers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: FeatureTypeId
    """The layer's feature type, which provisioning creates."""

    acquisition_region_record_ref: str = "project_region"
    """The region the layer covers (the buffered one when a buffer is set)."""

    acquisition_bounds: tuple[float, float, float, float] | None = None
    """Injected by ``resolve_runtime_params``: that region's bounds (EPSG:4326), which
    the scene search needs before the reuse key, and which no setting knows."""


class Sentinel2Search(BaseModel):
    """Where a layer loader finds its Sentinel-2 scenes, and which it skips."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stac_url: str = "https://earth-search.aws.element84.com/v1"
    """STAC API serving the scenes."""

    collection: str = "sentinel-2-c1-l2a"
    """Sentinel-2 L2A collection, Collection 1 (reflectance offset applied)."""

    max_scene_cloud_pct: float = Field(default=90.0, ge=0, le=100)
    """Scenes with at least this much cloud over their whole tile are skipped
    (``eo:cloud_cover``; legacy's 90)."""
