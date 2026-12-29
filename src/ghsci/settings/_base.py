"""Shared Pydantic base and spatial value types for ProjectConfig models."""

from __future__ import annotations

from typing import Annotated, Any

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


class UploadedFile(SettingsModel):
    """The name and size of the file a section points to, for the web app to show.

    Never an input: a change here changes no result (``without_file_names``)."""

    original_filename: str | None = None
    """The name of the file as uploaded: the stored path is an opaque one."""
    size_bytes: int | None = None
    """The uploaded file's size in bytes."""


FILE_NAME_FIELDS = frozenset(UploadedFile.model_fields)


def without_file_names(dumped: Any) -> Any:
    """``dumped`` settings without the ``UploadedFile`` fields, at any depth: what an
    identity of the settings is made of."""
    if isinstance(dumped, dict):
        return {
            key: without_file_names(value)
            for key, value in dumped.items()
            if key not in FILE_NAME_FIELDS
        }
    if isinstance(dumped, list):
        return [without_file_names(value) for value in dumped]
    return dumped


__all__ = [
    "FILE_NAME_FIELDS",
    "CRSCode",
    "SettingsModel",
    "UploadedFile",
    "validate_authority_code",
    "without_file_names",
]
