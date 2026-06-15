"""Worker-level error type, shared by the indicator worker + its collaborators
(the input resolver and result writer) so none of them import each other just
for the exception."""

from __future__ import annotations


class IndicatorWorkerError(RuntimeError):
    """Worker-level failure (input resolution, kernel exception, persistence
    error). Wraps the originating exception as the cause."""

    code = "indicator_worker"


__all__ = ["IndicatorWorkerError"]
