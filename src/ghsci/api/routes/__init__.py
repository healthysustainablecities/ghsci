"""API routes module."""

# Import all route modules
from .indicators import router as indicators
from .jobs import router as jobs
from .projects import router as projects
from .results import router as results
from .settings import router as settings
from .sse import router as sse
from .status import router as status
from .tiles import router as tiles

__all__ = [
    "status",
    "indicators",
    "jobs",
    "results",
    "settings",
    "sse",
    "projects",
    "tiles",
]
