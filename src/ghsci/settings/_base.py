"""Shared Pydantic base and spatial value types for ProjectConfig models."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict


def validate_authority_code(value: str) -> str:
    """Validate an ``AUTHORITY:CODE`` CRS identifier (e.g. ``'EPSG:5635'``)."""
    authority, sep, code = value.partition(":")
    if not sep or not authority.strip() or not code.strip():
        raise ValueError("CRS id must be 'AUTHORITY:CODE', e.g. 'EPSG:5635'")
    return value


CRSCode = Annotated[str, AfterValidator(validate_authority_code)]


class SettingsModel(BaseModel):
    """Strict-key, docstring-documented configuration model.

    Every ``ProjectConfig`` section inherits this so ``extra="forbid"`` and
    ``use_attribute_docstrings=True`` are never accidentally omitted from the
    published JSON Schema.
    """

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)


__all__ = ["CRSCode", "SettingsModel", "validate_authority_code"]
