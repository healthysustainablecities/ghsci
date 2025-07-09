# Expose the factory at the package level
from .factory import make_datasource

__all__ = ["make_datasource"]