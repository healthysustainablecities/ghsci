"""Tier 1 — the Report settings page offers exactly the languages the report
ships in."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ghsci.i18n import SHIPPED

pytestmark = pytest.mark.unit

_UI = Path(__file__).resolve().parents[2] / "svelte/src/lib/report/languages.ts"


def test_the_settings_page_offers_the_shipped_languages() -> None:
    offered = re.findall(r"'([A-Za-z0-9-]+)'", _UI.read_text())
    assert offered == list(SHIPPED)
