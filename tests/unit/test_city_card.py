"""Tier 2 — the shareable city card: what it prints, and the files it makes."""

from __future__ import annotations

import io
import re
import struct
from datetime import UTC, datetime

import pypdf
import pytest
import shapely

from ghsci.reports.card import card_view, number, outline_svg, render_card

pytestmark = pytest.mark.unit

_VALUES = {
    "region_population": 379_235.0,
    "region_area_sqkm": 37.1,
    "pop_pct_access_500m_convenience_score": 92.4,
    "pop_pct_access_500m_pt_any_score": 97.0,
    "pop_pct_nh_population_density_meets_threshold": 95.2,
}
_LABELS = {
    "pop_pct_access_500m_convenience_score": "Access to a convenience store",
    "pop_pct_access_500m_pt_any_score": "Access to any public transport",
    "pop_pct_nh_population_density_meets_threshold": "Dense enough for walking",
}


def _view() -> dict[str, object]:
    return card_view(
        name="Las Palmas",
        country="Spain",
        values=_VALUES,
        labels=_LABELS,
        computed_at=datetime(2026, 10, 9, tzinfo=UTC),
    )


def test_numbers_print_as_the_overview_prints_them() -> None:
    assert [number(v) for v in (379_235.0, 130.0, 84.0, 78.44, 0.0)] == [
        "379,235",
        "130",
        "84",
        "78.4",
        "0",
    ]


def test_the_card_prints_the_headline_shares_it_has() -> None:
    view = _view()
    assert view["meta"] == "Spain · 379,235 people · 37.1 km²"
    # The card's order; any stop stands in for frequent service, as in the
    # report; a share the city lacks is left out rather than printed as 0.
    assert view["stats"] == [
        {"value": "92.4%", "label": "Access to a convenience store"},
        {"value": "97%", "label": "Access to any public transport"},
        {"value": "95.2%", "label": "Dense enough for walking"},
    ]
    assert view["footer"] == (
        "Computed 9 Oct 2026 · Global Healthy & Sustainable City Indicators"
    )


def test_the_outline_fills_its_box_and_keeps_its_shape() -> None:
    # 0.02° square at 60° N: true width is half its height.
    region = shapely.box(10.0, 60.0, 10.02, 60.02)
    svg = outline_svg(region)
    xs = [float(x) for x in re.findall(r"[ML](-?[\d.]+) ", svg)]
    ys = [float(y) for y in re.findall(r"[ML]-?[\d.]+ (-?[\d.]+)", svg)]
    assert 0 <= min(xs) and max(xs) <= 220 and 0 <= min(ys) and max(ys) <= 220
    assert (max(xs) - min(xs)) / (max(ys) - min(ys)) == pytest.approx(0.5, rel=0.01)


def test_one_page_png_and_pdf() -> None:
    outline = outline_svg(shapely.box(-15.45, 28.05, -15.40, 28.15))
    png = render_card(_view(), outline, "png")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", png[16:24]) == (1600, 840)  # 800 x 420 pt at 2x

    reader = pypdf.PdfReader(io.BytesIO(render_card(_view(), None, "pdf")))
    assert len(reader.pages) == 1
    page = reader.pages[0]
    assert (float(page.mediabox.width), float(page.mediabox.height)) == (800, 420)
    text = page.extract_text()
    assert "Las Palmas" in text
    assert "Dense enough for walking" in text
