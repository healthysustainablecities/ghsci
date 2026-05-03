"""FastAPI surface — minimal in M1; expanded incrementally.

The application is constructed via ``ghsci.api.app.create_app(backend)``
so tests can inject an in-memory backend without touching globals. The
full HTTP surface is described in ``docs/architecture/17_API_DESIGN.md``.
"""

from ghsci.api.app import create_app, create_app_from_deployment

__all__ = ["create_app", "create_app_from_deployment"]
