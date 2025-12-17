"""Custom API exceptions."""

from fastapi import HTTPException, status


class APIException(HTTPException):
    """Base API exception."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(status_code=status_code, detail=detail)


class ValidationError(APIException):
    """Validation error."""

    def __init__(self, detail: str):
        super().__init__(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


class NotFoundError(APIException):
    """Resource not found error."""

    def __init__(self, detail: str):
        super().__init__(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


class InternalServerError(APIException):
    """Internal server error."""

    def __init__(self, detail: str = "Internal server error"):
        super().__init__(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=detail
        )


class JobEnqueueError(InternalServerError):
    """Raised when job fails to enqueue to async queue."""

    def __init__(self, job_id: str, reason: str):
        self.job_id = job_id
        super().__init__(detail=f"Job {job_id} failed to enqueue: {reason}")


class IndicatorNotFoundError(NotFoundError):
    """Raised when indicator doesn't exist."""

    def __init__(self, indicator_id: str):
        self.indicator_id = indicator_id
        super().__init__(detail=f"Indicator '{indicator_id}' not found")


class JobNotFoundError(NotFoundError):
    """Raised when job doesn't exist."""

    def __init__(self, job_id: str):
        self.job_id = job_id
        super().__init__(detail=f"Job '{job_id}' not found")


class GeocodingError(ValidationError):
    """Raised when geocoding lookup fails."""

    def __init__(self, location: str, message: str = None):
        self.location = location
        detail = f"Geocoding failed for '{location}'"
        if message:
            detail += f": {message}"
        super().__init__(detail=detail)


class LayerLoadError(ValidationError):
    """Raised when loading spatial layers fails."""

    def __init__(self, layer_id: str, message: str = None):
        self.layer_id = layer_id
        detail = f"Failed to load layer '{layer_id}'"
        if message:
            detail += f": {message}"
        super().__init__(detail=detail)


class IndicatorExecutionError(InternalServerError):
    """Raised when indicator computation fails."""

    def __init__(self, indicator_id: str, job_id: str, message: str = None):
        self.indicator_id = indicator_id
        self.job_id = job_id
        detail = f"Indicator '{indicator_id}' (job {job_id}) failed"
        if message:
            detail += f": {message}"
        super().__init__(detail=detail)
