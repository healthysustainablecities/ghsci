"""API routes module."""

# Import all route modules
from .health import router as health
from .indicators import router as indicators
from .jobs import router as jobs
from .results import router as results
from .settings import router as settings
from .websocket import router as websocket
from .projects import router as projects
from .tiles import router as tiles
__all__ = ['health', 'indicators', 'jobs', 'results', 'settings', 'websocket', 'projects', 'tiles']
