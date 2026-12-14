"""GRDI's operator copy is read only when its bytes are GRDI v1's."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.loaders.builtins import _grdi
from tests._support import sentinel2 as s2


def test_verified_returns_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = s2.grdi_copy(tmp_path, monkeypatch)
    assert _grdi.verified(root, "shdi") == root / "shdi.tif"


def test_verified_refuses_other_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = s2.grdi_copy(tmp_path, monkeypatch)
    with (root / "imr.tif").open("ab") as file:
        file.write(b"\0")
    with pytest.raises(ValueError, match="is not GRDI"):
        _grdi.verified(root, "imr")
