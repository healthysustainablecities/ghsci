"""What a run's failure record calls an exception a test caught."""

from __future__ import annotations

from pathlib import Path

from ghsci.diagnostics import FailureEnvelopeFactory
from ghsci.redaction import Redactor


def failure_code(exc: BaseException) -> str:
    factory = FailureEnvelopeFactory(redactor=Redactor(Path()), runtime_manifest=dict)
    return factory.from_exception(exc, component="test", operation="test").error_code
