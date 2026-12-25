"""Top-level DeploymentConfig (Layer A1, operator-tunable knobs)."""

from __future__ import annotations

import os
from typing import Any

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from ghsci.settings.deployment.auth import AuthSettings
from ghsci.settings.deployment.executor import (
    ExecutorSettings,
    LineageSettings,
    LoggingSettings,
    QueueSettings,
)
from ghsci.settings.deployment.mail import MailSettings
from ghsci.settings.deployment.reporting import ReportingSettings
from ghsci.settings.deployment.services import (
    CacheSettings,
    EarthEngineSettings,
    GeocodingSettings,
    GtfsSettings,
    UsgsSettings,
)
from ghsci.settings.deployment.storage import (
    SpatialServingSettings,
    StorageSettings,
)
from ghsci.settings.deployment.web import (
    CorsSettings,
    I18nSettings,
    PrivacySettings,
    ServerSettings,
)


class DeploymentConfig(BaseSettings):
    """Top-level deployment configuration.

    Read once at process start. Standard ``pydantic-settings`` loading:
    ``GHSCI_<section>__<field>`` environment variables populate the nested
    models (precedence: explicit kwargs > env > defaults). ``extra="forbid"``
    rejects an unknown field of a known section, and
    ``_reject_variables_that_set_nothing`` a misspelled section and a single
    underscore written for two; env vars without the ``GHSCI_`` prefix are
    ignored, so web-server vars (``PORT``, ``ORIGIN``, …) can share the same
    ``.env`` without colliding.
    """

    model_config = SettingsConfigDict(
        env_prefix="GHSCI_",
        env_nested_delimiter="__",
        extra="forbid",
    )

    edition: str = "community"
    """Which build this process is. Selects the composition — and, for the
    server edition, the storage default that goes with it (see
    ``_server_edition_defaults_to_postgres``).

    The single-machine build is ``community`` and must stay the default: an
    install that sets no environment at all gets the edition that needs no
    external services. Another edition sets its own name, and the composition root
    is the only thing that reads this — no branch on it belongs in a route, a
    repository, or an indicator (ADR 0007).

    A plain string rather than a ``Literal`` so this package does not have to name
    an edition it does not contain."""

    storage: StorageSettings = Field(default_factory=StorageSettings)
    queue: QueueSettings = Field(default_factory=QueueSettings)

    @model_validator(mode="before")
    @classmethod
    def _reject_variables_that_set_nothing(cls, data: Any) -> Any:
        """``pydantic-settings`` nests ``GHSCI_<x>__<y>`` only when ``<x>`` is a
        section, so ``GHSCI_STORGE__DATA_DIR`` and ``GHSCI_AUTH_MODE`` never
        reach the model: no error, and the default stays in force."""
        for name in os.environ:
            if not name.upper().startswith("GHSCI_"):
                continue
            rest = name[len("GHSCI_") :].lower()
            section, nested, _ = rest.partition("__")
            if nested:
                if section not in cls.model_fields:
                    raise ValueError(
                        f"{name} sets nothing: {section!r} is not a settings section"
                    )
                continue
            for known, field in cls.model_fields.items():
                fields = getattr(field.annotation, "model_fields", {})
                if rest.startswith(f"{known}_") and rest[len(known) + 1 :] in fields:
                    raise ValueError(
                        f"{name} sets nothing: a section and its field are "
                        f"joined by two underscores (GHSCI_{known.upper()}__...)"
                    )
        return data

    @model_validator(mode="before")
    @classmethod
    def _server_edition_defaults_to_postgres(cls, data: Any) -> Any:
        """The server edition's storage default IS Postgres.

        A default is a claim about what a thing is for, and the server edition
        exists to run against a database server — leaving its default at the
        embedded engine meant every deployment carried one extra setting to
        say the obvious, and forgetting it silently ran the wrong storage.

        Edition-scoped on purpose, in ``mode="before"`` so it fills only a
        genuinely ABSENT value: an explicit ``storage.backend`` — kwarg or
        ``GHSCI_STORAGE__BACKEND`` — always wins, so a server-edition install
        can still opt back to DuckDB by saying so. The community edition is
        untouched: its default stays the engine that needs no external
        services, which is the reason it is the default edition at all.
        """
        if isinstance(data, dict) and data.get("edition") == "server":
            storage = data.get("storage")
            if storage is None:
                return {**data, "storage": {"backend": "postgres"}}
            if isinstance(storage, dict) and "backend" not in storage:
                return {**data, "storage": {"backend": "postgres", **storage}}
        return data

    executor: ExecutorSettings = Field(default_factory=ExecutorSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    lineage: LineageSettings = Field(default_factory=LineageSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    geocoding: GeocodingSettings = Field(default_factory=GeocodingSettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    gtfs: GtfsSettings = Field(default_factory=GtfsSettings)
    earth_engine: EarthEngineSettings = Field(default_factory=EarthEngineSettings)
    usgs: UsgsSettings = Field(default_factory=UsgsSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    mail: MailSettings = Field(default_factory=MailSettings)
    spatial_serving: SpatialServingSettings = Field(
        default_factory=SpatialServingSettings
    )
    reporting: ReportingSettings = Field(default_factory=ReportingSettings)
    i18n: I18nSettings = Field(default_factory=I18nSettings)
    privacy: PrivacySettings = Field(default_factory=PrivacySettings)

    @model_validator(mode="after")
    def _derive_cache_dir_from_data_dir(self) -> DeploymentConfig:
        """Keep ``storage.data_dir`` the single storage-root knob.

        Cache and file-lineage paths follow it unless an operator explicitly
        configured either path.  In particular, the lineage default must not be
        CWD-relative: releases and containers commonly have a read-only working
        directory, and an offline reset of a relocated data tree must not leave
        application-owned lineage files behind elsewhere.
        """
        if "dir" not in self.cache.model_fields_set:
            self.cache.dir = self.storage.data_dir / "cache"
        if (
            self.lineage.transport == "file"
            and "file_path" not in self.lineage.model_fields_set
        ):
            self.lineage.file_path = self.storage.data_dir / "logs" / "openlineage"
        return self
