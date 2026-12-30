"""``RegionLoader`` — root derived loader producing the project region.

Per ``docs/architecture/19_POPULATION_VERTICAL_SLICE.md`` "Curated
features": the region is one of the spatial-unit options the
population workflow attaches values to. RegionLoader reads the
``region`` definition from the project config (passed in
``ctx.params``) and writes a single ``region`` feature to
``curated.feature``.

The loader is a **thin adapter** over the reusable ``ghsci.roi`` module:
it maps ``RegionLoaderParams`` to an ``ghsci.roi`` spec, calls
``resolve_roi`` to acquire the EPSG:4326 polygon (bounds / file / place /
WKT / GeoJSON),
then wraps it into a ``FeatureWrite``. Geometry handling, file reading,
and geocoding dispatch all live in ``ghsci.roi`` — the loader keeps only
the GHSCI concerns (feature emission, idempotency ``source_fingerprint``,
Raw-zone caching of the geocoder response, the ``DeploymentConfig``-aware
geocoder factory).

The loader is decorated as ``provider="derived"`` with empty
``upstream_loaders`` (it consumes project intent, not another loader's
output) — the "root derived" pattern documented on the ``@source_loader``
decorator.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci._hashing import canonical_digest
from ghsci.geocoding import GeocodingService
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    ExternalFileReport,
    LoaderContext,
)
from ghsci.roi import (
    BoundsSpec,
    FileSpec,
    GeoJSONSpec,
    PlaceSpec,
    WKTSpec,
    require_valid_lonlat_bbox,
    resolve_roi,
)
from ghsci.roi._geometry import (
    DEFAULT_BUFFER_QUAD_SEGS,
    LEGACY_STUDY_BUFFER_M,
    buffer_polygon,
    planar_area_km2,
    region_metric_crs,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

_LOG = logging.getLogger("ghsci.loaders.region")

REGION_SOURCE_RECORD_REF = "project_region"
"""The fixed ``source_record_ref`` stamped on the analysis region feature.

A second ``project_region_buffered`` feature is also emitted when
``RegionLoaderParams.buffer_m > 0`` (edge-effect-mitigation buffer used
for data acquisition); see ``REGION_BUFFERED_SOURCE_RECORD_REF``.

Reporting and aggregation scope defaults to this analysis region. Acquisition
loaders, including RasterGrid population/grid coverage for Explore, are pointed
at the buffered region by the resolver when a buffer is configured; loaders that
produce reportable features keep separate analysis-region relationships."""

REGION_BUFFERED_SOURCE_RECORD_REF = "project_region_buffered"
"""``source_record_ref`` of the buffered acquisition region (emitted only when
``buffer_m > 0``). Same ``feature_type`` as the analysis region; the two
features coexist because they differ by ``source_record_ref``."""


def analysis_region(region_rows: Iterable[Any]) -> Any | None:
    """The analysis region among a project's ``region`` features: the one stamped
    ``REGION_SOURCE_RECORD_REF``, never its buffered acquisition twin. ``None``
    for a project that predates the explicit region feature."""
    return next(
        (
            row
            for row in region_rows
            if row.source_record_ref == REGION_SOURCE_RECORD_REF
        ),
        None,
    )


_REGION_KINDS = ("bounds", "file", "place", "wkt", "geojson")


def _spec_as_plain(value: Any) -> Any:
    """Normalize an ``ghsci.roi`` spec (or already-dumped dict, or ``None``)
    to a plain JSON-serializable value for fingerprint hashing — so the
    fingerprint doesn't re-enumerate each spec's fields by hand."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


def _make_geocoder() -> GeocodingService:
    """Build the geocoding service from ``DeploymentConfig.geocoding``.

    Module-level seam: tests inject a fake by monkeypatching this function
    (mirrors ``OsmLoader._resolve_auto_extract``), so the ``place`` mode is
    fully offline-testable. v1 ships the Nominatim adapter;
    ``DeploymentConfig.geocoding.provider`` is pinned to ``"nominatim"`` and
    its endpoint / User-Agent / throttle knobs come from the operator's
    ``GHSCI_GEOCODING__*`` environment.
    """
    from ghsci.geocoding.provider import region_geocoder_from_deployment

    return region_geocoder_from_deployment()


def _cache_geocoder_response(ctx: LoaderContext, raw: bytes) -> None:
    """Write the raw geocoder response to the content-addressed Raw zone.

    Nominatim's usage policy requires client-side caching; this also gives an
    audit trail of the resolved boundary.
    """
    import hashlib

    digest = hashlib.sha256(raw).hexdigest()
    dest_dir = ctx.raw_dir / digest[:2] / digest
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / "response.json").write_bytes(raw)


class RegionLoaderParams(BaseModel):
    """Validated input for ``RegionLoader``.

    The project region is defined one of five ways, selected by ``kind``; each
    ``kind`` is backed by a same-named field carrying the matching ``ghsci.roi``
    spec (``kind="file"`` → ``file: FileSpec``, etc.). Exactly one source field
    is set; the validator rejects the others.

    Legacy GHSCI's ``urban_intersection: true`` makes the region the boundary
    intersected with the urban centre (``_01``). There is no clip step: use
    ``kind="file"`` with the intersected polygon. The urban-centre polygon alone
    (GHS-UCDB, with a ``where`` filter) is that region only where it lies inside the
    boundary.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str = "bounds"
    """One of ``bounds`` / ``file`` / ``place`` / ``wkt`` / ``geojson``;
    selects the same-named source field."""

    bounds: BoundsSpec | None = None
    """Required when ``kind="bounds"``. Bounding box (``bbox``) in ``crs``
    (EPSG:4326 only at this layer)."""

    file: FileSpec | None = None
    """Required when ``kind="file"``. Polygon from a vector file
    (``path`` / ``layer`` / ``where`` / ``source_crs`` fallback)."""

    place: PlaceSpec | None = None
    """Required when ``kind="place"``. Geocoding request (its own validator
    enforces the osm-pin pairing)."""

    wkt: WKTSpec | None = None
    """Required when ``kind="wkt"``. Inline WKT polygon in ``crs``."""

    geojson: GeoJSONSpec | None = None
    """Required when ``kind="geojson"``. Inline GeoJSON geometry / Feature /
    FeatureCollection (EPSG:4326)."""

    feature_type_id: str
    """The pre-registered ``feature_type.id`` for ``region``. The loader
    doesn't manage the feature_type lifecycle; it just stamps the id on the
    feature row."""

    buffer_m: float = LEGACY_STUDY_BUFFER_M
    """Edge-effect buffer (metres) for data acquisition (default 1600, the legacy
    ``study_buffer``). ``0`` = analysis region only. When ``> 0``, ``derive`` also
    emits a ``project_region_buffered`` feature (the analysis region buffered by
    this distance in ``buffer_crs``). The resolver sets this from
    ``ProjectConfig.region.buffer_m``."""

    buffer_crs: str | None = None
    """The project's ``metric_crs``, which the resolver always passes when it is set.
    ``None`` → the UTM zone of the plain (unbuffered) region. Checked on the study area
    (``region_metric_crs``), used for the buffer and the planar area, and written on the
    analysis region as ``metric_crs``, where the network, open space, places of interest,
    vegetation and custom areas read it. The population grid and heat resolve theirs
    from the same plain region, by the same rule (``resolve_metric_crs``)."""

    accept_distortion: bool = Field(
        default=False,
        # Left out of every dump while off, as ``planar_area`` is.
        exclude_if=lambda value: not value,
    )
    """The project keeps ``buffer_crs`` although it is over the 0.5 % distance error, up
    to 4 % (``metric_crs.accept_distortion``). Never applies to an auto-picked zone."""

    buffer_quad_segs: int = Field(
        default=DEFAULT_BUFFER_QUAD_SEGS,
        ge=1,
        # Left out of every dump while it is the default, so the stored parameters and
        # the fingerprint (both inputs of the ingestion key) of every project that does
        # not set it stay byte-identical.
        exclude_if=lambda value: value == DEFAULT_BUFFER_QUAD_SEGS,
    )
    """Segments per quarter circle of the buffer's rounded corners. The default (16)
    is shapely's; PostGIS draws 8, so ``legacy_v4_16`` has the resolver pass 8 to cut
    the same region legacy GHSCI did."""

    planar_area: bool = Field(
        default=False,
        # Left out of every dump while off, so the stored parameters and the fingerprint
        # of every project that does not set it stay byte-identical.
        exclude_if=lambda value: not value,
    )
    """Stamp the analysis region with its area in the metric CRS (``buffer_crs``, else the
    region's UTM zone): ``planar_area_km2`` and ``planar_area_crs``, the area legacy
    GHSCI takes of its study region (``ST_Area(geom) / 10^6``). The resolver sets this
    under a methodology whose ``region_area`` is ``"planar"``."""

    @model_validator(mode="after")
    def _consistent_kind(self) -> RegionLoaderParams:
        # Pydantic v2 wraps validator exceptions as ValidationError; ValueError
        # is the right kind for "config we got is wrong" — the runner re-raises
        # it uniformly as LoaderRegistryError.
        if self.kind not in _REGION_KINDS:
            raise ValueError(
                f"RegionLoader: kind must be one of {_REGION_KINDS}; got {self.kind!r}."
            )
        # Each kind is backed by a same-named field. Exactly the matching one
        # must be set; the rest must be empty.
        sources = {
            "bounds": self.bounds,
            "file": self.file,
            "place": self.place,
            "wkt": self.wkt,
            "geojson": self.geojson,
        }
        if sources[self.kind] is None:
            raise ValueError(
                f"RegionLoader: kind={self.kind!r} requires the {self.kind!r} "
                "field to be set."
            )
        for name, value in sources.items():
            if name != self.kind and value is not None:
                raise ValueError(
                    f"RegionLoader: kind={self.kind!r} rejects the {name!r} "
                    f"field (set kind={name!r} to use it)."
                )

        if self.kind == "bounds":
            assert self.bounds is not None
            if self.bounds.crs != "EPSG:4326":
                raise ValueError(
                    f"RegionLoader v1 requires bounds in EPSG:4326; got "
                    f"{self.bounds.crs!r}. Use kind='file' for another CRS "
                    "(auto-reprojected)."
                )
            # The shared validator rejects out-of-order / out-of-range bboxes —
            # a config typo that would otherwise fail confusingly deep in the
            # raster/network loaders.
            require_valid_lonlat_bbox(self.bounds.bbox)
        # place's osm-pin pairing is enforced by PlaceSpec's own validator.
        return self


class RegionExpectations(ExpectationSet):
    """Validation suite for the region feature. v1 region projects have
    exactly one region feature, so ``expected_min_features=1`` is a backstop —
    ``derive`` either returns exactly one feature or raises (degenerate bbox
    and empty file polygon are rejected before this check)."""

    expected_min_features: int = 1


@source_loader(
    provider="derived",
    integration_role="region",
    upstream_loaders=[],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["region"],
    parameters=RegionLoaderParams,
    expectation_set=RegionExpectations,
)
class RegionLoader:
    """Root derived loader; consumes project region intent, writes one
    ``region`` feature (via ``ghsci.roi.resolve_roi``)."""

    @staticmethod
    def key_params(params: dict[str, Any]) -> dict[str, Any]:
        """What of ``params`` the reuse key reads (``KeyParamsHook``): all of it
        but a region file's ``path``, which the API stages under a new name on
        every apply. Its bytes are in ``source_fingerprint``."""
        if not isinstance(params.get("file"), dict):
            return params
        file = {k: v for k, v in params["file"].items() if k != "path"}
        return {**params, "file": file}

    @classmethod
    def source_fingerprint(cls, params: dict[str, Any]) -> str:
        """Content fingerprint extending the ingestion idempotency key.

        ``kind="file"`` reads an external polygon file; without a byte
        fingerprint a re-apply after the file changes at the same path could
        reuse a stale ``succeeded`` ingestion_run and silently rewrite the
        region under the prior run's lineage (runner contract,
        ``loaders/runner.py``). Hash the ``file`` polygon bytes. ``kind="bounds"``
        reads no files — its content lives in params, so hash the
        region-defining params instead (never ``None``).

        ``kind="place"`` is geocoded at run time, so its fingerprint is the
        **request identity** (query + disambiguators) — stable across re-applies
        of the same place. (This classmethod runs before the fetch and has no
        access to the response, so it can't fingerprint the resolved geometry;
        cross-apply determinism relies on Nominatim stability or an explicit
        ``osm_id`` pin.)
        """

        from ghsci.loaders._fingerprint import sha256_files

        # The buffer changes the emitted (buffered) feature for every kind, so it
        # is part of every fingerprint material below.
        material: dict[str, Any] = {
            "buffer_m": params.get("buffer_m", LEGACY_STUDY_BUFFER_M),
            "buffer_crs": params.get("buffer_crs"),
        }
        if params.get("accept_distortion"):
            material["accept_distortion"] = True
        # Only when set: the default must not move any existing project's fingerprint.
        quad_segs = params.get("buffer_quad_segs", DEFAULT_BUFFER_QUAD_SEGS)
        if quad_segs != DEFAULT_BUFFER_QUAD_SEGS:
            material["buffer_quad_segs"] = quad_segs
        if params.get("planar_area"):
            material["planar_area"] = True

        file_spec = params.get("file")
        file_path = (
            file_spec.get("path")
            if isinstance(file_spec, dict)
            else getattr(file_spec, "path", None)
        )
        if params.get("kind") == "place":
            # Request identity = the whole PlaceSpec (query + disambiguators).
            material.update(
                {"kind": "place", **(_spec_as_plain(params.get("place")) or {})}
            )
        elif file_path:
            # ``kind="file"`` reads external bytes — hash them so a same-path edit
            # shifts the key (rather than reusing a stale succeeded run).
            material.update(
                {
                    "kind": "file",
                    "file_sha256": sha256_files(
                        [file_path], error_prefix="RegionLoader.source_fingerprint"
                    ),
                    # Without ``path``: the resolver stages every upload to a
                    # fresh random path, so the path changed the fingerprint of
                    # identical bytes on every apply.
                    "file": {
                        k: v
                        for k, v in (_spec_as_plain(file_spec) or {}).items()
                        if k != "path"
                    },
                }
            )
        else:
            # No external file (bounds / wkt / geojson): the region is fully
            # determined by params, so hash the region-defining spec.
            material.update(
                {
                    "kind": params.get("kind", "bounds"),
                    "bounds": _spec_as_plain(params.get("bounds")),
                    "wkt": _spec_as_plain(params.get("wkt")),
                    "geojson": _spec_as_plain(params.get("geojson")),
                }
            )

        return canonical_digest(material)

    @classmethod
    def external_file_reports(cls, params: dict[str, Any]) -> list[ExternalFileReport]:
        """Raw-zone inventory entry for the ``kind="file"`` polygon file.

        Every other kind (bounds / place / wkt / geojson) reads no external
        files — the region is fully determined by params."""
        from pathlib import Path

        file_spec = params.get("file")
        file_path = (
            file_spec.get("path")
            if isinstance(file_spec, dict)
            else getattr(file_spec, "path", None)
        )
        if params.get("kind") != "file" or not file_path:
            return []
        path = Path(file_path)
        fmt = path.suffix.lstrip(".").lower() or "vector"
        return [ExternalFileReport(path=path, format=fmt)]

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = RegionLoaderParams.model_validate(ctx.params)

        # The stored geometry is ALWAYS EPSG:4326 (the v1 invariant); record
        # that in attrs. ``params.crs`` (the input bbox CRS) lives in the config
        # snapshot for lineage, not on the feature.
        attrs: dict[str, Any] = {"crs": "EPSG:4326", "kind": params.kind}
        if params.kind == "bounds":
            assert params.bounds is not None  # validator guarantees this
            spec: Any = params.bounds
            attrs["bbox"] = list(params.bounds.bbox)
        elif params.kind == "file":
            assert params.file is not None  # validator guarantees
            spec = params.file
            if params.file.layer is not None:
                attrs["layer"] = params.file.layer
            if params.file.where is not None:
                attrs["where"] = params.file.where
        elif params.kind == "place":
            assert params.place is not None  # validator guarantees
            spec = params.place
        elif params.kind == "wkt":
            assert params.wkt is not None  # validator guarantees
            spec = params.wkt
            # The geometry is already in geometry_wkb_hex; record only the input
            # CRS (when it isn't the EPSG:4326 default), not the full WKT string.
            if params.wkt.crs != "EPSG:4326":
                attrs["source_crs"] = params.wkt.crs
        else:  # kind == "geojson"
            assert params.geojson is not None  # validator guarantees
            spec = params.geojson
            attrs["geojson_type"] = params.geojson.geojson.get("type")

        roi = resolve_roi(
            spec, geocoder=_make_geocoder() if params.kind == "place" else None
        )

        if params.kind == "place":
            attrs.update(_place_attributes(roi.provenance))
            if roi.raw_bytes is not None:
                _cache_geocoder_response(ctx, roi.raw_bytes)
        elif params.kind == "file":
            attrs.update(_file_attributes(roi.provenance))

        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        def _region_feature(
            geom: Any, record_ref: str, feat_attrs: dict[str, Any]
        ) -> FeatureWrite:
            return FeatureWrite(
                feature_type_id=feature_type_id,
                type_slug="region",
                source_id=ctx.source_id,
                ingestion_run_id=ctx.ingestion_run_id,
                geometry_wkb_hex=wkb_hex(geom),
                source_record_ref=record_ref,
                attributes_json=feat_attrs,
                # Reuse the run's start time so feature.valid_from matches the
                # ingestion_run's timestamp (per 06_CANONICAL_DATA_MODEL.md).
                valid_from=ctx.started_at,
            )

        # The run's one metric CRS: picked and checked here, read by the loaders that
        # ``buffer_crs`` lists (``_upstreams.run_metric_crs``).
        crs, error = region_metric_crs(
            roi.geometry,
            params.buffer_crs,
            buffer_m=params.buffer_m,
            accept_distortion=params.accept_distortion,
        )
        attrs["metric_crs"] = crs
        # Rounded: an attribute is part of the region's identity.
        attrs["metric_crs_error"] = round(error, 6)
        if params.planar_area:
            attrs["planar_area_km2"], attrs["planar_area_crs"] = planar_area_km2(
                roi.geometry, crs
            )

        # The analysis region (unbuffered): population grid, indicators, area.
        features = [_region_feature(roi.geometry, REGION_SOURCE_RECORD_REF, attrs)]

        # Optional buffered acquisition region (edge-effect mitigation): the
        # network / POIs / open-space / sample-points are acquired against this.
        if params.buffer_m > 0:
            buffered_attrs: dict[str, Any] = {
                "crs": "EPSG:4326",
                "kind": params.kind,
                "buffered_from": REGION_SOURCE_RECORD_REF,
                "buffer_m": params.buffer_m,
            }
            if params.buffer_crs is not None:
                buffered_attrs["buffer_crs"] = params.buffer_crs
            if params.buffer_quad_segs != DEFAULT_BUFFER_QUAD_SEGS:
                buffered_attrs["buffer_quad_segs"] = params.buffer_quad_segs
            features.append(
                _region_feature(
                    buffer_polygon(
                        roi.geometry,
                        params.buffer_m,
                        crs=crs,
                        quad_segs=params.buffer_quad_segs,
                    ),
                    REGION_BUFFERED_SOURCE_RECORD_REF,
                    buffered_attrs,
                )
            )

        return CuratedWriteBatch(features=features)


def _place_attributes(provenance: dict[str, Any]) -> dict[str, Any]:
    """Map an ``ghsci.roi`` place provenance dict to the region feature's
    ``attributes_json`` keys (OSM provenance + ODbL attribution)."""
    attrs: dict[str, Any] = {
        "query": provenance["query"],
        "display_name": provenance["display_name"],
        "attribution": provenance["source"],
        "license": provenance["licence"],
    }
    if provenance.get("country_code") is not None:
        attrs["country_code"] = provenance["country_code"]
    if provenance.get("osm_type") is not None:
        attrs["osm_type"] = provenance["osm_type"]
    if provenance.get("osm_id") is not None:
        attrs["osm_id"] = provenance["osm_id"]
    if provenance.get("osm_type") is not None and provenance.get("osm_id") is not None:
        # Surface the resolved OSM identity so operators can pin it for
        # reproducible re-resolution (see PlaceSpec.osm_id).
        _LOG.info(
            "RegionLoader geocoded %r -> %s/%s (%s); pin osm_type/osm_id for "
            "reproducible re-resolution.",
            provenance["query"],
            provenance["osm_type"],
            provenance["osm_id"],
            provenance["display_name"],
        )
    return attrs


def _file_attributes(provenance: dict[str, Any]) -> dict[str, Any]:
    """Map an ``ghsci.roi`` file provenance dict to the region feature's
    ``attributes_json`` CRS-lineage keys. ``output_crs`` is omitted — it is
    always EPSG:4326, identical to the feature's ``crs``."""
    attrs: dict[str, Any] = {"source_crs_used": provenance["source_crs_used"]}
    if provenance.get("declared_file_crs") is not None:
        attrs["declared_crs"] = provenance["declared_file_crs"]
    if provenance.get("source_crs") is not None:
        attrs["source_crs"] = provenance["source_crs"]
    return attrs


__all__ = [
    "RegionExpectations",
    "analysis_region",
    "RegionLoader",
    "RegionLoaderParams",
]
