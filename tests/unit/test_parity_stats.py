"""The parity study's agreement statistics are the study's own file, unchanged."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

from ghsci.imagery import parity_stats

pytestmark = pytest.mark.unit

#: ``stats.py`` in the study's ``FROZEN-2026-11-02.sha256``.
FROZEN = "31f0b105294ec302f7e45491cc375632aae1ab04ca737a634a972f1df1a9c13f"


def test_the_statistics_are_the_frozen_file() -> None:
    found = hashlib.sha256(Path(parity_stats.__file__).read_bytes()).hexdigest()
    assert found == FROZEN


def test_the_frozen_file_still_runs_here() -> None:
    """Its own self-check: equal classes pass, a shifted value fails."""
    rng = np.random.default_rng(1)
    x, y = rng.uniform(0, 20000, 500), rng.uniform(0, 20000, 500)
    reference = rng.normal(0.3, 0.1, 500)
    shifted = parity_stats.continuous(reference + 0.1, reference, x, y, bias_max=0.02)
    assert shifted["decision"] == "FAIL"
    classes = rng.integers(1, 6, 500).astype(float)
    assert parity_stats.classes(classes, classes, x, y)["decision"] == "PASS"
