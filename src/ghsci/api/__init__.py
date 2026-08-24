"""FastAPI surface — minimal in M1; expanded incrementally.

The application is constructed via ``ghsci.api.app.create_app(backend)``
so tests can inject an in-memory backend without touching globals. The
full HTTP surface is described in ``docs/architecture/17_API_DESIGN.md``.

**Service-layer boundary (when to add a ``*_service.py``).** Extract a service
module when the route does NON-TRIVIAL domain work; let routes call
repositories directly for trivial reads. A route needs a ``*_service.py`` when
it does ANY of: (a) multi-step geometry / external-IO orchestration (e.g.
``region_service`` — ROI resolve + buffer + geocode + disk cache + temp-file
staging); (b) response assembly that joins multiple repositories or computes
derived values (e.g. ``layers_service`` — feature-count ∩ registry join +
server-side choropleth quantiles). Otherwise the route reads repositories
directly — a single ``repo.method()`` + Pydantic mapping is NOT a service
(projects list/draft/delete, assets inventory, current-region read, indicators
list). Don't wrap a trivial read in a service for symmetry.
"""

from ghsci.api.app import build_app, create_app, create_app_from_deployment

__all__ = ["build_app", "create_app", "create_app_from_deployment"]
