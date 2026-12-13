"""Heat has the two legacy methods only (slice 5): the reviewed method and its CHELSA
season are gone."""

from __future__ import annotations

import importlib.util
from typing import get_args

import pytest

from ghsci.loaders.builtins._layer_roles import HeatMethod

pytestmark = pytest.mark.unit


def test_reviewed_heat_is_gone() -> None:
    assert get_args(HeatMethod) == ("legacy_open", "legacy_ee")
    assert importlib.util.find_spec("ghsci.imagery.chelsa") is None
