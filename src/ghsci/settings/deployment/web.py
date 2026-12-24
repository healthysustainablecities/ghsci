"""HTTP server, CORS, i18n, and privacy-notice deployment settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ghsci.settings.deployment._shared import _drop_retired


class ServerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _ignore_retired(cls, data: Any) -> Any:
        return _drop_retired("server", data)

    body_size_limit_mb: int = Field(default=10, ge=1)
    # API-request admission to the process-serialized DuckDB execution gate
    # (ghsci.api.db_gate). These govern request admission, not the executor.
    db_max_pending_requests: int = Field(default=16, ge=1)
    """Max DB requests admitted+queued at the gate; excess → 503 immediately."""
    db_admission_timeout_s: float = Field(default=2.0, gt=0)
    """Bounded wait for an execution slot; exceeded-before-start → 503."""
    db_max_concurrent_execution: int = Field(default=8, ge=1)
    """Worker threads the gate runs DB callables in. A RESOURCE cap, not the DuckDB
    serializer (that is _GLOBAL_LOCK, per statement). >1 so one slow handler (e.g. the
    layers manifest build) can't hold the only slot and starve concurrent DB requests
    into 503s — they interleave on _GLOBAL_LOCK as they did pre-gate. Must be <=
    db_max_pending_requests."""

    @model_validator(mode="after")
    def _concurrency_within_pending(self) -> ServerSettings:
        if self.db_max_concurrent_execution > self.db_max_pending_requests:
            raise ValueError(
                "db_max_concurrent_execution must not exceed db_max_pending_requests"
            )
        return self

    enable_docs: bool = True
    """Serve the interactive API docs (``/docs``, ``/redoc`` and Swagger's
    ``/docs/oauth2-redirect``).

    These are not a reference page: Swagger UI's "Try it out" issues real
    requests, including mutating ones, from the visitor's browser. With
    ``auth.mode=disabled`` (the default) there is no authentication
    (``16_SECURITY_AND_DEPLOYMENT.md``), so on any reachable host that is a
    ready-made console handed to whoever finds it. It grants no access the open
    API does not already give — but there is no reason to publish the control
    panel too.

    True by default because a workstation is where they earn their keep; set
    False wherever the host is reachable. ``/openapi.json`` is unaffected — the
    schema is data, and disabling it would also break the docs when they *are*
    enabled (FastAPI registers them only alongside a schema URL)."""

    frontend_dir: Path | None = None
    """Directory holding the built SPA (``adapter-static`` output — a flat tree with
    ``index.html`` at its root). Unset means no frontend is mounted, which is how
    every test and any API-only deployment runs."""

    serve_frontend: bool = False
    """Production assertion that the frontend is actually being served. With
    ``frontend_dir`` optional, a dropped environment variable would otherwise yield a
    perfectly *healthy* API with no UI behind it — health checks cannot see the
    difference. When true, a missing or unreadable ``frontend_dir`` is a startup
    failure instead."""


class CorsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_origins: list[str] = Field(default_factory=list)
    """Empty by default: FastAPI serves the SPA itself, so the browser is
    same-origin and needs no CORS grant at all — including ``expose_headers``,
    which a same-origin ``fetch`` ignores. The previous ``["*"]`` default let any
    web origin call the mutating API and shipped in every deployment that never
    set ``GHSCI_CORS__ALLOW_ORIGINS``.

    Note this is not a CSRF control: CORS governs what *another* origin's
    JavaScript may read from a response, not whether the request was made. Set
    explicitly only for a genuinely split-origin deployment."""

    allow_credentials: bool = False
    max_age_s: int = 86400


class I18nSettings(BaseModel):
    """Which of the app's languages this deployment offers."""

    model_config = ConfigDict(extra="forbid")

    preview_languages: list[str] = Field(default_factory=list)
    """Languages whose translations are still drafts (``preview`` in
    ``ghsci/i18n/languages.json``) that this deployment offers anyway, for
    development and review: ``GHSCI_I18N__PREVIEW_LANGUAGES='["es"]'``. Empty
    in production, so nobody meets an unreviewed translation."""

    @field_validator("preview_languages")
    @classmethod
    def _previews_only(cls, value: list[str]) -> list[str]:
        from ghsci.i18n.languages import ui_languages

        previews = {lang.tag for lang in ui_languages() if lang.status == "preview"}
        unknown = sorted(set(value) - previews)
        if unknown:
            raise ValueError(
                f"{unknown} are not preview languages; preview languages: {sorted(previews)}"
            )
        return value


class PrivacySettings(BaseModel):
    """What the privacy notice says about whoever runs this deployment.

    The notice (``GET /api/v1/privacy``, the app's ``/privacy`` page) states
    what the APPLICATION does from the code and the settings that drive it.
    What only the operator knows — who they are, how to reach them, on what
    legal basis they process, where it is hosted, who supervises them, how
    long the host keeps logs and backups — differs per deployment, because
    GHSCI is open source and self-hosters run it too. So it is configured
    here, and every field left ``None`` is rendered as "the operator of this
    deployment has not stated …", never filled with a guess.

    Free text, shown as text (never as markup or a link): the operator writes
    it in the words they want readers to see.
    """

    model_config = ConfigDict(extra="forbid")

    controller_name: str | None = None
    """Who decides why and how personal data is processed here (GDPR Art.
    13(1)(a)) — usually the institution running the deployment."""

    controller_contact: str | None = None
    """How to reach the controller, and where requests to see, correct or
    delete data go: an address, an email, or both."""

    dpo_contact: str | None = None
    """The data protection officer's contact (Art. 13(1)(b)), where the
    controller has one."""

    legal_basis: str | None = None
    """The legal basis for processing (Art. 13(1)(c)). The operator's to
    state: the application cannot know whether it runs under a contract, a
    public task or a legitimate interest."""

    hosting_provider: str | None = None
    """Who hosts the server, a recipient of everything on it (Art. 13(1)(e))."""

    third_country_transfers: str | None = None
    """Whether data leaves the EEA and on what safeguards (Art. 13(1)(f)) — for
    example through the hosting provider or an enabled Google/GitHub sign-in."""

    supervisory_authority: str | None = None
    """The data protection authority a person may complain to (Art.
    13(2)(d))."""

    log_retention_days: int | None = Field(default=None, ge=1)
    """How long the host keeps the system journal and the web server's logs.
    Host configuration, not the application's: set it to what the installed
    journald and logrotate settings enforce (``deploy/journald``,
    ``deploy/logrotate``; docs/DEPLOY.md)."""

    access_log_addresses: Literal["network", "full"] | None = None
    """What the web server's access log keeps of a visitor's IP address:
    ``network`` once ``deploy/nginx/ghsci-privacy-http.conf`` is installed and
    the vhost logs with it (the /24 or /48), ``full`` with the distro's
    default format. Host configuration again, so the operator states it."""

    backup_retention_days: int | None = Field(default=None, ge=1)
    """The longest any backup keeps a copy of the data. An erased account
    stays in older backups until they age out, and the deletion page says so
    with this number."""
