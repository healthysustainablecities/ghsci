"""Tier 2 — the spatial report's text: legacy GHSCI's rules, its deviations fixed.

Expected strings are legacy's own, as its Las Palmas 2025 example report
prints them (reference run of global-indicators 08f9614e).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ghsci.reports.context import ReportPicture
from ghsci.reports.view import build_view
from ghsci.settings.reporting import ReportingConfig, ReportLanguage
from tests._support.reports import las_palmas_context

pytestmark = pytest.mark.unit


def test_english_texts_are_legacys() -> None:
    texts = build_view(las_palmas_context(), "en")["texts"]
    assert texts["title_city"] == "Las Palmas de Gran Canaria, Spain 2025 (DRAFT ONLY)"
    assert (
        texts["title_series_line2"]
        == "Spatial indicators for healthy and sustainable cities"
    )
    assert texts["walkability_above_median_pct"] == (
        "99.2% of the population in Las Palmas de Gran Canaria live in neighbourhoods "
        "with walkability scoring\xa0above\xa0the median of 25 cities internationally (Box 1)"
    )
    assert texts["pct_access_500m_pt_label"].startswith("89.4% of the population")
    assert texts["Mean 1000 m neighbourhood population per km²"].endswith(
        "(5,700 people per km²)"
    )
    assert texts["25 city study header"].startswith("Box 1: The Lancet Global Health")
    assert texts["citations"].startswith(
        "Full details of the data and methods are available at: "
        "https://www.healthysustainablecities.org"
    )
    assert texts["citations"].endswith(
        "Global Observatory of Healthy and Sustainable Cities 2026"
    )


def test_spanish_numbers_use_spanish_format() -> None:
    texts = build_view(las_palmas_context(), "es")["texts"]
    assert texts["walkability_above_median_pct"].startswith(
        "El 99,2\xa0% de la población"
    )
    assert "(5.700 " in texts["Mean 1000 m neighbourhood population per km²"]
    assert texts["pct_80"] == "80\xa0%"


def test_a_missing_summary_uses_that_languages_text() -> None:
    """R-01: legacy printed the English summary in the Spanish report."""
    es = build_view(las_palmas_context(), "es")["texts"]["summary_spatial"]
    assert es.startswith("Después de revisar los resultados de su ciudad")


def test_a_context_heading_without_text_is_not_printed() -> None:
    """R-04: legacy printed 'Environmental disaster context' over an empty blurb."""
    texts = build_view(las_palmas_context(), "en")["texts"]
    assert texts["Environmental disaster context blurb"] == ""
    assert texts["Environmental disaster context"] == ""
    assert texts["City context"] == "Las Palmas de Gran Canaria context"


def test_publication_ready_drops_every_draft_marking() -> None:
    reporting = ReportingConfig(
        publication_ready=True, languages={"en": ReportLanguage()}
    )
    view = build_view(las_palmas_context(reporting=reporting), "en")
    assert view["texts"]["disclaimer"] == ""
    assert "DRAFT" not in view["texts"]["title_city"]
    assert "DRAFT" not in view["texts"]["citation_doi"]
    assert "DRAFT" not in view["title"]
    # ready, and nothing written for these: both heading and text go
    assert view["texts"]["Additional context"] == ""


def test_citation_has_no_double_full_stop() -> None:
    """R-08."""
    doi = build_view(las_palmas_context(authors=["A. Author, B. Author."]), "en")[
        "texts"
    ]["citation_doi"]
    assert doi.startswith("A. Author, B. Author. 2025. 1000 Cities Challenge report:")
    assert doi.endswith("(example report) (DRAFT ONLY).")


def test_photographs_replace_the_request_for_one() -> None:
    without = build_view(las_palmas_context(), "en")
    assert without["texts"]["hero_alt_1"].startswith("Please provide a high resolution")
    picture = ReportPicture(
        file="images/cover.jpg", credit="J. Doe, 2025", description="A street"
    )
    view = build_view(las_palmas_context(cover_image=picture), "en")
    assert view["images"]["hero_image_1"] == {
        "src": "images/cover.jpg",
        "alt": "A street",
    }
    assert view["texts"]["Image 1 credit"] == "J. Doe, 2025"
    assert "hero_alt_1" in view["hidden"]


def test_legend_with_and_without_boundary_layers() -> None:
    both = build_view(las_palmas_context(), "en")["texts"]
    assert both["study region legend patch text a"] == (
        "Administrative boundary\n(Instituto Geográfico Nacional (2019))"
    )
    assert both["study region legend patch text c"].startswith(
        "Study region boundary\n("
    )
    alone = build_view(las_palmas_context(boundary_sources=[]), "en")
    assert alone["texts"]["study region legend patch text b"] == ""
    assert "study region legend patch b" not in alone["images"]


def test_persian_is_right_to_left_with_its_digits_and_shifts() -> None:
    view = build_view(las_palmas_context(), "fa")
    assert view["dir"] == "rtl"
    assert view["fonts"][0] == "Vazirmatn"
    assert view["texts"]["year"] == "۲۰۲۵"
    assert view["shifts"]["Low"] == {"dx": -18}
    assert view["keep_words"] is False


def test_a_long_title_moves_the_lines_below_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """check_and_update_report_title_layout: past 70 characters, 8 mm down."""
    from ghsci.i18n import Catalogue

    original = Catalogue.t

    def long_title(self: Catalogue, key: str, **words: str) -> str:
        return "x" * 71 if key == "spatial_indicators" else original(self, key, **words)

    monkeypatch.setattr(Catalogue, "t", long_title)
    shifts = build_view(las_palmas_context(), "en")["shifts"]
    assert shifts["1:title_series_line1"] == {"dy": 8}
    assert shifts["1:disclaimer"] == {"dy": 8}


RADAR = json.loads(
    (Path(__file__).parent / "fixtures/report_figures/legacy_radar.json").read_text()
)["languages"]


@pytest.mark.parametrize("tag", ["en", "es"])
def test_radar_text_is_legacys(tag: str) -> None:
    figure = build_view(las_palmas_context(), tag)["figures"]["access_profile"]
    texts = [t["body"] for t in figure["texts"]]
    legacy = RADAR[tag]
    assert texts[:6] == [label["text"] for label in legacy["labels"]]
    # legacy's centre caption ends in an empty line (a trailing "\n")
    assert texts[-1] == legacy["texts"][-1]["text"].rstrip("\n")
    assert figure["legend"]["body"] == legacy["legend"]["text"]


def test_radar_axis_values_are_localised() -> None:
    """R-03: legacy prints "0%", "50%", "100%" in every language."""
    texts = [
        t["body"]
        for t in build_view(las_palmas_context(), "es")["figures"]["access_profile"][
            "texts"
        ]
    ]
    assert texts[6:9] == ["0\xa0%", "50\xa0%", "100\xa0%"]


def test_a_missing_share_is_not_evaluated_without_a_number() -> None:
    """R-20: legacy printed "(not evaluated)" over "(0.0%)"."""
    context = las_palmas_context()
    bars = [
        *context.access_profile[:5],
        context.access_profile[5].model_copy(update={"value": None}),
    ]
    texts = build_view(context.model_copy(update={"access_profile": bars}), "en")[
        "figures"
    ]["access_profile"]["texts"]
    assert (
        texts[5]["body"] == "Public\ntransport\nwith regular\nservice (not\nevaluated)"
    )


def test_no_access_profile_no_figure() -> None:
    view = build_view(las_palmas_context(access_profile=[]), "en")
    assert "access_profile" not in view["figures"]
