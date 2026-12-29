"""The errors reading imagery raises, apart from the libraries that read it."""


class EarthEngineUnavailable(RuntimeError):
    """Earth Engine cannot be used: not configured, not reachable, or it refused."""
