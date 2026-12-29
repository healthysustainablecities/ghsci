"""External services and cache deployment settings (geocoding, cache, imagery, GTFS)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from ghsci.settings.deployment._shared import TransportableSecret, _empty_str_to_none


class GeocodingSettings(BaseModel):
    """Operator knobs for ``RegionLoader``'s ``kind="place"`` mode.

    The default backend is the public OSM Nominatim endpoint — free, global,
    and the only widely-available open geocoder that returns boundary
    *polygons*. Its usage policy is binding (descriptive User-Agent, ≤1
    request/second, client-side caching); the defaults below keep an
    out-of-the-box deployment compliant, and operators pointing at a
    self-hosted Nominatim override ``endpoint`` (and can relax
    ``min_interval_s``).
    """

    model_config = ConfigDict(extra="forbid")

    provider: Literal["nominatim"] = "nominatim"
    endpoint: str = "https://nominatim.openstreetmap.org"
    user_agent: str = "ghsci/2 (+https://github.com/healthysustainablecities/ghsci)"
    """Descriptive User-Agent sent on every geocoding request. Nominatim's
    usage policy requires one that identifies the application; the default
    identifies GHSCI. Override with a contact address for production use."""

    timeout_s: int = 30
    max_results: int = 10
    min_interval_s: float = 1.0
    """Minimum seconds between requests (Nominatim public-endpoint cap is 1
    req/s). Lower only when targeting a self-hosted instance."""

    max_retries: int = 3
    """Retries with exponential backoff on 429 / 503 / 5xx responses."""

    @field_validator("user_agent")
    @classmethod
    def _non_empty_user_agent(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError(
                "geocoding.user_agent must be a non-empty, descriptive "
                "string (Nominatim usage policy)."
            )
        return value


class CacheNamespacePolicy(BaseModel):
    """Per-namespace cache policy (backend + TTL + size bound)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend: Literal["file", "memory"] = "file"
    ttl_s: int = 604_800  # 7 days
    threshold: int = 2_048
    """Max entries before LRU pruning — bounds the on-disk/in-memory size."""


class MapTileCachePolicy(CacheNamespacePolicy):
    """The ``map_tiles`` policy: the shared fields plus a byte budget.

    Its ``file`` backend is one SQLite database under ``cache.dir/map_tiles/``
    (``ghsci.storage.sqlite.tile_cache``), not cachelib's file per entry, whose
    prune stalled the event loop once the cache was full. There ``threshold``
    is the entry cap (0 for none) and eviction is least recently used, a read
    counting as a use; ``max_bytes`` is a second bound, and whichever is
    reached first evicts. The ``memory`` backend is cachelib's, as before, and
    has no byte budget.
    """

    max_bytes: int = Field(default=536_870_912, ge=1_048_576)
    """Bytes of tiles the ``file`` backend keeps (default 512 MiB). The entry
    cap alone allowed ~1.4 GB if every entry were a metro's largest overview
    tile; at the measured means it is reached first (1024 tiles, 60-230 MB)."""


class CacheSettings(BaseModel):
    """Server-side caching (see ``docs/architecture/CACHING.md``).

    Backed by ``cachelib`` — no Redis in v1 (``file``/``memory`` only) — except
    the ``file`` backend of ``map_tiles``, a SQLite database. The cache is an
    optimization (fail-open): a fault degrades to the source. The
    ``geocoding`` namespace persists to files so a reload/restart serves a
    previously-resolved boundary **without** re-hitting Nominatim (whose policy
    *requires* result caching).
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    """Global kill-switch — ``False`` disables all caching (debugging)."""

    dir: Path = Path("data/cache")
    """Root for ``file`` backends. Derived from ``storage.data_dir`` unless set
    explicitly. Must be a persistent path (not ``/tmp``). Disposable."""

    loader_max_bytes: int = Field(default=21_474_836_480, ge=536_870_912)
    """Maximum catalog-managed Tier-1 loader payloads (default 20 GiB).

    Enforced at startup and periodically under per-artifact leases. Oldest
    accessed source artifacts are removed first; derived project artifacts and
    active-run files are never part of this budget.
    """

    geocoding: CacheNamespacePolicy = Field(
        default_factory=lambda: CacheNamespacePolicy(backend="file", ttl_s=604_800)
    )
    region_preview: CacheNamespacePolicy = Field(
        default_factory=lambda: CacheNamespacePolicy(
            backend="file",
            ttl_s=2_592_000,  # 30 days
        )
    )
    custom_area_preview: CacheNamespacePolicy = Field(
        default_factory=lambda: CacheNamespacePolicy(
            backend="file",
            ttl_s=2_592_000,  # 30 days, as the region preview
        )
    )
    """The custom-areas preview of a file over a region, keyed on the digest of the
    region geometry it clipped to, the rules and shape versions, the file's sha256 and
    its read options: a file cache like ``region_preview``,
    so reopening Settings reads no file again."""
    map_tiles: MapTileCachePolicy = Field(
        default_factory=lambda: MapTileCachePolicy(
            backend="file",
            ttl_s=604_800,  # one build generation is immutable for seven days
            threshold=1024,
        )
    )
    """Version-keyed baseline MVT responses, one per tile and indicator result
    set. The bounds keep large tiles from growing the disposable cache without
    limit: a mean tile measured 57–223 KB (Las Palmas, Rome), so 1024 entries
    is about 60–230 MB, and ``max_bytes`` caps the metro case. 256 entries
    thrashed once each indicator had tiles of its own (a city view is ~16
    tiles x ~20 indicators)."""
    gtfs_check: CacheNamespacePolicy = Field(
        default_factory=lambda: CacheNamespacePolicy(
            backend="file",
            ttl_s=21_600,  # the catalogue's hosted copies refresh about daily
            threshold=4096,
        )
    )
    """Per-feed facts for a study area (stops inside it, dates, modes): one
    entry per feed and area, so a settings page reopened the same day reads
    no zip again."""
    default: CacheNamespacePolicy = Field(
        default_factory=lambda: CacheNamespacePolicy(backend="memory", ttl_s=3_600)
    )
    """Fallback policy for any namespace without an explicit entry."""

    def policy_for(self, namespace: str) -> CacheNamespacePolicy:
        return {
            "geocoding": self.geocoding,
            "region_preview": self.region_preview,
            "custom_area_preview": self.custom_area_preview,
            "map_tiles": self.map_tiles,
            "gtfs_check": self.gtfs_check,
        }.get(namespace, self.default)

    def dir_for(self, namespace: str) -> Path:
        """The on-disk cache subdirectory for a namespace (rooted at ``dir``).
        Single source for file-cache paths — e.g. ``dir_for("population")`` is
        where auto-fetched population rasters land. Mirrors ``policy_for``."""
        return self.dir / namespace


class EarthEngineSettings(BaseModel):
    """Google Earth Engine access for the vegetation index (the yearly NDVI average).

    Both are needed to use Earth Engine; with either missing, a green run says so
    instead of starting. Only the key file's path is held here, never its contents."""

    model_config = ConfigDict(extra="forbid")

    project: str | None = None
    """The Google Cloud project Earth Engine bills and authorises the requests to
    (``GHSCI_EARTH_ENGINE__PROJECT``)."""
    service_account_key_file: Path | None = None
    """Path to the service account's JSON key
    (``GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE``), registered for Earth Engine
    in that project."""

    @field_validator("project", "service_account_key_file", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: Any) -> Any:
        # an env file's ``KEY=`` is not a project named "" or the key file "."
        return _empty_str_to_none(value)


class UsgsSettings(BaseModel):
    """A USGS account for heat's open route: with it the route reads from USGS the
    Landsat scenes the open catalogues lack and legacy's top-of-atmosphere albedo
    (``ghsci.imagery.usgs``); without it the route names those scenes and stands surface
    reflectance in for the albedo. Optional."""

    model_config = ConfigDict(extra="forbid")

    username: str | None = None
    """The account's user name (``GHSCI_USGS__USERNAME``)."""
    m2m_token: TransportableSecret | None = None
    """An application token of that account with the Machine-to-Machine scope
    (``GHSCI_USGS__M2M_TOKEN``). Masked in every dump but the worker transport."""

    @field_validator("username", "m2m_token", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: Any) -> Any:
        # an env file's ``KEY=`` is not an account named ""
        return _empty_str_to_none(value)

    def credentials(self) -> tuple[str, str] | None:
        """The user name and token, for the session that signs in; ``None`` without
        both."""
        if self.username is None or self.m2m_token is None:
            return None
        return self.username, self.m2m_token.get_secret_value()


class GtfsSettings(BaseModel):
    """Public-transport (GTFS) service-fetch settings.

    The keyless Mobility Database provider needs nothing here. Discovery no
    longer offers Transitland, but projects that already fetch a Transitland
    feed still download it with this key (``GHSCI_GTFS__TRANSITLAND_API_KEY``)."""

    model_config = ConfigDict(extra="forbid")

    transitland_api_key: TransportableSecret | None = None
    mobilitydatabase_refresh_token: SecretStr | None = None
    """Optional, free with a Mobility Database account
    (``GHSCI_GTFS__MOBILITYDATABASE_REFRESH_TOKEN``). With it the settings page
    offers a feed's earlier copies, for a study of an earlier year; without it
    everything else works the same. Used by the API process only: masked in every
    dump, the worker transport included."""
    link_secret_keys: SecretStr | None = None
    """The key ring that seals the key a pasted timetable link carries in its
    query string (``GHSCI_GTFS__LINK_SECRET_KEYS``): ``version:urlsafe-b64,...``
    of 32-byte keys, the first one sealing, in the TOTP ring's format. The
    project keeps the link without its query; the query is sealed in the
    project's store, bound to the project and the link. Without a ring, a link
    with a query string is refused when it is added. A ring of its own, not the
    TOTP one, so rotating either leaves the other's secrets alone. Used by the
    API process only: masked in every dump, the worker transport included."""
    link_download_deadline_s: float = Field(default=600.0, gt=0)
    """How long a pasted link's download may take in all, in a run and on the
    settings page, however steadily its server sends
    (``GHSCI_GTFS__LINK_DOWNLOAD_DEADLINE_S``); each read has a timeout of its
    own besides. A pasted link is a city's feed, not a national catalogue one."""

    def transitland_key(self) -> str | None:
        """The key's value, for the one request that sends it."""
        key = self.transitland_api_key
        return key.get_secret_value() if key is not None else None

    def mobilitydatabase_token(self) -> str | None:
        """The refresh token's value, for the API client that exchanges it."""
        token = self.mobilitydatabase_refresh_token
        return token.get_secret_value() if token is not None else None

    def link_secret_key_ring(self) -> str | None:
        """The link key ring's value, for the API process's ``KeyRing``."""
        ring = self.link_secret_keys
        return ring.get_secret_value() if ring is not None else None
