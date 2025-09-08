"""Simple logging utilities for vector tile operations.

Provides basic logging functionality using only the standard Python logging module.
All custom monitoring and structured logging has been removed for consistency.
"""

import logging


def get_logger(name: str) -> logging.Logger:
    """Get a standard Python logger instance.

    Args:
        name: Logger name, typically __name__ of the calling module

    Returns:
        Standard Python logger instance
    """
    return logging.getLogger(name)
