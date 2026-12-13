"""The control plane is a required input of ``create_app`` (spec D2)."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from ghsci.api.app import create_app


def test_create_app_requires_a_control_plane() -> None:
    with pytest.raises(TypeError, match="control_plane"):
        create_app(Mock())  # type: ignore[call-arg]
