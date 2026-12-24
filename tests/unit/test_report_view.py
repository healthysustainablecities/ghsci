"""Tier 2 — the spatial report's text: legacy GHSCI's rules, its deviations fixed.

Expected strings are legacy's own, as its Las Palmas 2025 example report
prints them (reference run of global-indicators 08f9614e).
"""

from __future__ import annotations

import json
import re
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
import shapely

from ghsci.i18n import SHIPPED, Catalogue
from ghsci.reports import figures as F
from ghsci.reports.context import (
    ReportAreas,
    ReportImagery,
    ReportMap,
    ReportMethod,
    ReportPicture,
    ReportStudyRegion,
)
from ghsci.reports.view import _MAPS, _tick_labels, build_view
from ghsci.settings.reporting import ReportingConfig, ReportLanguage
from tests._support.reports import (
    green_and_heat_maps,
    las_palmas_about,
    las_palmas_context,
)

pytestmark = pytest.mark.unit

MESSAGES = Path(__file__).parents[2] / "src" / "ghsci" / "i18n" / "messages"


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
    assert "Crameri" not in texts["citations"]  # legacy's colours, no longer used


def _with_settings(distance: int, density: int) -> Any:
    context = las_palmas_context()
    stats = context.stats.model_copy(
        update={
            "public_transport_distances_m": [500, distance],
            "large_open_space_distances_m": [distance],
            "green_space_distances_m": [distance],
            "population_density_threshold": float(density),
            "population_density_threshold_published": False,
        }
    )
    bars = [
        b.model_copy(update={"distances_m": [distance]}) for b in context.access_profile
    ]
    return context.model_copy(update={"stats": stats, "access_profile": bars})


def test_the_texts_name_the_distance_and_threshold_of_the_results() -> None:
    texts = build_view(las_palmas_context(), "en")["texts"]
    assert "live within 500m of public transport" in texts["pct_access_500m_pt_label"]
    assert texts["access_profile_text"].endswith("within 500 metres (m)")

    view = build_view(_with_settings(800, 4000), "en")
    texts = view["texts"]
    assert "within 500–800m of public transport" in texts["pct_access_500m_pt_label"]
    assert (
        "within 800m of public open space"
        in texts["pct_access_500m_public_open_space_large_score_label"]
    )
    assert "within 800m of" in texts["green_space_accessibility_label"]
    assert texts["access_profile_text"].endswith("within 800 metres (m)")
    # not the published threshold: no claim about the probability of walking
    assert texts["Mean 1000 m neighbourhood population per km²"].endswith(
        "live in neighbourhoods with at least 4,000 people per km²"
    )
    assert (
        "80% probability"
        in texts["Mean 1000 m neighbourhood street intersections per km²"]
    )
    profile = view["figures"]["access_profile"]
    assert "within\n800m" in profile["texts"][-1]["body"].replace(" ", "\n")
    # the 25 cities were measured at 500 m, whatever this project's walk
    assert profile["legend"]["body"].endswith("(500 m)")


def test_bars_at_different_distances_each_name_their_own() -> None:
    context = las_palmas_context()
    bars = list(context.access_profile)
    bars[0] = bars[0].model_copy(update={"distances_m": [800]})
    profile = build_view(context.model_copy(update={"access_profile": bars}), "en")[
        "figures"
    ]["access_profile"]
    assert "800 m" in profile["texts"][0]["body"]
    assert "500 m" in profile["texts"][1]["body"]
    assert "500–800m" in profile["texts"][-1]["body"]


@pytest.mark.parametrize("tag", SHIPPED)
def test_every_language_names_the_results_distance(tag: str) -> None:
    texts = build_view(_with_settings(850, 4000), tag)["texts"]
    distance = Catalogue(tag).number(850)
    for name in (
        "pct_access_500m_pt_label",
        "pct_access_500m_public_open_space_large_score_label",
        "green_space_accessibility_label",
        "access_profile_text",
    ):
        assert distance in texts[name], name
    assert (
        Catalogue(tag).number(4000)
        in texts["Mean 1000 m neighbourhood population per km²"]
    )
    assert "{" not in " ".join(texts.values())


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


@pytest.mark.parametrize("tag", SHIPPED)
def test_text_not_written_yet_points_to_settings(tag: str) -> None:
    """The web app has no configuration file to edit (legacy's wording)."""
    cat = Catalogue(tag)
    for key in (
        "city_context_blurb",
        "demographics_and_health_equity_blurb",
        "summary_spatial",
        "author_names",
    ):
        text = cat.t(key)
        assert "Settings > Report" in text, key
        assert "summary_spatial" not in text
    citations = build_view(las_palmas_context(), tag)["texts"]["citations"]
    assert "New project" in citations
    assert ".yml" not in citations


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
        image=b"\xff\xd8 a photograph", credit="J. Doe, 2025", description="A street"
    )
    view = build_view(las_palmas_context(cover_image=picture), "en")
    assert view["images"]["hero_image_1"] == {
        "src": F.picture_file(picture),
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


@pytest.mark.parametrize("tag", ["en", "fa", "ja", "zh", "zh-Hant"])
def test_every_language_can_fall_back_to_the_deployments_cjk_fonts(tag: str) -> None:
    """A city named in Chinese or Japanese prints in any language's report where
    the deployment has those fonts; the language's own fonts stay first."""
    fonts = build_view(las_palmas_context(), "en" if tag == "en" else tag)["fonts"]
    assert {"Noto Sans SC", "Noto Sans TC", "Noto Sans JP"} <= set(fonts)
    assert fonts[0] == ("Vazirmatn" if tag == "fa" else "DejaVu Sans")
    assert len(fonts) == len(set(fonts))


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


MAPS = json.loads(
    (Path(__file__).parent / "fixtures/report_figures/legacy_maps.json").read_text()
)["cases"]
_ELEMENT = {
    "walkability": "all_cities_walkability",
    "public_transport": "pct_access_500m_pt.jpg",
    "population_density": "local_nh_population_density",
}


@pytest.mark.parametrize("case", sorted(MAPS))
def test_maps_are_laid_out_as_legacys(case: str) -> None:
    """Legacy's walkability map for Las Palmas, and its grid stretched to a tall and
    two wide cities: the map, colour bar and every text within 1 pt. The other maps
    are laid out by the same rules, but have the web app's classes under their bars."""
    legacy = MAPS[case]
    name = case.split(":")[1]
    lo, hi = legacy["colour_bar_range"]
    drawn = ReportMap(
        svg="<svg/>",
        extent=tuple(legacy["extent"]),
        data_min=lo,
        data_max=hi,
    )
    view = build_view(las_palmas_context(maps={name: drawn}), legacy["lang"])
    figure = view["figures"][_ELEMENT[name]]
    assert figure["layers"][0]["box"] == pytest.approx(legacy["ax"], abs=1)
    texts = {t["body"]: t for t in figure["texts"]}
    for label in legacy["tick_labels"]:
        placed = texts.pop(label["text"])
        assert (placed["x"], placed["y"]) == pytest.approx(
            (label["centre_x"], label["top"]), abs=1
        )
    north = texts.pop(legacy["north"]["text"])
    assert (north["x"], north["y"]) == pytest.approx(
        (legacy["north"]["centre_x"], legacy["north"]["top"]), abs=1
    )
    bar = legacy["scale_bar"]
    scale = texts.pop(bar["text"])
    assert (scale["x"], scale["y"]) == pytest.approx(
        (bar["label_centre_x"], bar["label_top"]), abs=1
    )
    assert texts == {}
    overlay = figure["layers"][1]["svg"]
    tip = re.search(r'<path fill="#000000" d="M([\d.]+) ([\d.]+)L', overlay)
    assert tip and (float(tip[1]), float(tip[2])) == pytest.approx(
        legacy["arrow_tip"], abs=0.5
    )
    assert _scale_bar(overlay) == pytest.approx(bar["bar"][:3], abs=0.5)


def test_every_map_the_project_has_is_drawn() -> None:
    figures = build_view(las_palmas_context(), "en")["figures"]
    assert set(_ELEMENT.values()) | {
        "local_nh_intersection_density",
        "pct_access_500m_public_open_space_large_score",
    } <= set(figures)
    assert (
        "local_nh_intersection_density"
        not in build_view(las_palmas_context(maps={}), "en")["figures"]
    )


STUDY_REGION = json.loads(
    (
        Path(__file__).parent / "fixtures/report_figures/legacy_study_region.json"
    ).read_text()
)


def test_the_study_region_map_is_laid_out_as_legacys() -> None:
    legacy = STUDY_REGION
    drawn = ReportStudyRegion(
        svg="<svg/>", extent=tuple(legacy["extent"]), width_m=legacy["region_width_m"]
    )
    figure = build_view(las_palmas_context(study_region=drawn), "en")["figures"][
        "study_region_context"
    ]
    assert figure["layers"][0]["box"] == pytest.approx(legacy["ax"], abs=0.01)
    scale, north, attribution = figure["texts"]
    bar = legacy["scale_bar"]
    assert scale["body"] == bar["text"]
    assert (scale["x"], scale["y"]) == pytest.approx(
        (bar["label_centre_x"], bar["label_top"]), abs=1
    )
    assert north["body"] == legacy["north"]["text"]
    assert (north["x"], north["y"]) == pytest.approx(
        (legacy["north"]["centre_x"], legacy["north"]["top"]), abs=0.01
    )
    overlay = figure["layers"][1]["svg"]
    tip = re.search(r'<path fill="#000000" d="M([\d.]+) ([\d.]+)L', overlay)
    assert tip and (float(tip[1]), float(tip[2])) == pytest.approx(
        legacy["arrow_tip"], abs=0.1
    )
    assert _scale_bar(overlay) == pytest.approx(bar["bar"][:3], abs=0.1)
    # legacy's attribution opens with an empty line and goes on with its
    # basemap's credit (there is no basemap yet)
    first = legacy["attribution"]["text"].split("\n")[1]
    assert first.startswith(attribution["body"] + " | ")
    assert (attribution["x"], attribution["y"]) == pytest.approx(
        (legacy["attribution"]["left"], legacy["attribution"]["top"] + 8.4), abs=0.01
    )
    assert attribution["ha"] == "left" and attribution["halo"]


def test_the_study_region_maps_text_is_in_the_reports_language() -> None:
    """R-06: legacy prints its scale bar and north arrow in English."""
    texts = build_view(las_palmas_context(), "fa")["figures"]["study_region_context"][
        "texts"
    ]
    assert texts[0]["body"].startswith("۱") or texts[0]["body"][0] in "۰۱۲۳۴۵۶۷۸۹"
    assert texts[1]["body"] == "شمال"


def _scale_bar(overlay: str) -> list[float]:
    """x, y and length of the scale bar drawn in an overlay."""
    found = re.search(r'stroke-width="1" d="M([\d.]+) ([\d.]+)H([\d.]+)V', overlay)
    assert found
    x, y, end = (float(v) for v in found.groups())
    return [x, y, end - x]


def test_the_maps_lie_on_their_frozen_imagery() -> None:
    """R-16: the imagery under each map, credited in its corner as legacy
    credits Esri's (6 pt, white at 70%, bottom left)."""
    context = las_palmas_context()
    view = build_view(context, "en")
    walkability = view["figures"]["all_cities_walkability"]
    imagery = context.maps["walkability"].basemap
    assert imagery is not None
    assert walkability["layers"][0] == {
        "src": F.basemap_file(imagery),
        "box": walkability["layers"][1]["box"],
        "alt": None,
    }
    credit = walkability["texts"][-1]
    assert credit["body"] == imagery.attribution
    assert (credit["size"], credit["fill"], credit["opacity"], credit["va"]) == (
        6,
        "#ffffff",
        0.7,
        "bottom",
    )
    region = view["figures"]["study_region_context"]
    assert region["texts"][-1]["body"].endswith("| Imagery: made up")
    # five maps on one window share one file
    files = F.report_files(context)
    assert sum(name.startswith("figures/basemap-") for name in files) == 2


def _about(tag: str, **overrides: object) -> dict[str, object]:
    context = las_palmas_context(about=las_palmas_about(**overrides))
    about = build_view(context, tag)["about"]
    assert isinstance(about, dict)
    return about


def test_the_about_page_states_how_the_figures_were_made() -> None:
    from ghsci.indicators.methodology import methodology_identity, resolve_methodology

    about = _about("en")
    assert about["title"] == "About these figures"
    items = {i["label"]: i["body"] for i in about["items"]}  # type: ignore[attr-defined]
    method = methodology_identity(resolve_methodology("legacy_v4_16"))
    assert items == {
        "Method": f"{method['label']}; SHA-256 of its rules: {method['policy_sha256']}",
        "Software": "GHSCI 215febb/0.1.0",
        "OpenStreetMap replication time": "2026-10-01 20:21 UTC",
        "Public transport timetables": (
            "Guaguas GTFS feed (Las Palmas de Gran Canaria, 2023-02-22); "
            "Interurban buses; service measured 07:00–19:00, Monday–Friday"
        ),
        "Population data": "Global Human Settlement Population (GHS-POP) 2023A, 2025",
        "Analysis grain": (
            "Grid cells of 100 m. The figures change with the cell size: in Monaco, "
            "walkability fell by 55% from 100 m to 250 m cells. Compare cities only "
            "at the same cell size."
        ),
    }


def test_the_about_page_credits_each_source_as_its_licence_asks() -> None:
    osm, population, guaguas, unstated = _about("en")["credits"]  # type: ignore[misc]
    assert osm == (
        "OpenStreetMap: © OpenStreetMap contributors. Licence: ODbL-1.0 "
        "(https://opendatacommons.org/licenses/odbl/1-0/). Contains information from "
        "OpenStreetMap, which is made available here under the Open Database License "
        "(ODbL). https://www.openstreetmap.org/copyright"
    )
    assert population.startswith(
        "Global Human Settlement Population (GHS-POP) 2023A: © European Commission JRC. "
        "Licence: CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/)"
    )
    assert population.endswith(
        "https://doi.org/10.2905/2FF68A52-5B5B-4A22-8F40-C41DA8332CFE"
    )
    assert "Licence: Public transit feed (see provider terms)" in guaguas
    assert unstated == (
        "Interurban buses. Licence not stated. "
        "https://mobilitydatabase.org/feeds/gtfs/mdb-1234"
    )


def test_the_about_page_is_in_the_reports_language() -> None:
    about = _about("es", grain_m=None, osm_replication=None)
    assert about["title"] == "Acerca de estas cifras"
    items = {i["label"]: i["body"] for i in about["items"]}  # type: ignore[attr-defined]
    assert items["Fecha de replicación de OpenStreetMap"] == "No consta"
    assert items["Horarios de transporte público"].endswith(
        "servicio medido de 07:00 a 19:00, lunes–viernes"
    )
    assert items["Unidad espacial de análisis"].startswith(
        "Los propios píxeles del ráster de población. Las cifras cambian"
    )
    assert about["credits"][-1].startswith(  # type: ignore[index]
        "Interurban buses. Licencia no indicada."
    )


@pytest.mark.parametrize("tag", ["ca", "fa"])
def test_a_language_without_the_pages_phrases_has_it_in_english(tag: str) -> None:
    """English phrases around Catalan or Persian numerals and day names would
    read in neither language: the page is English throughout, and says so."""
    about = _about(tag)
    assert (about["lang"], about["dir"], about["title"]) == (
        "en",
        "ltr",
        "About these figures",
    )
    assert about["items"] == _about("en")["items"]
    assert (_about("es")["lang"], _about("fa")["lang"]) == ("es", "en")


def test_results_computed_before_their_record_say_what_was_not_recorded() -> None:
    about = _about(
        "en",
        methods=[ReportMethod(label="legacy_v0")],
        software=[],
        osm_replication=None,
        population=None,
        timetables=None,
        credits=[],
    )
    items = {i["label"]: i["body"] for i in about["items"]}  # type: ignore[attr-defined]
    assert items["Method"] == "legacy_v0; the SHA-256 of its rules was not recorded"
    assert items["Software"] == items["Population data"] == "Not recorded"
    assert items["OpenStreetMap replication time"] == "Not recorded"
    assert items["Public transport timetables"] == "None"


def test_a_report_without_its_about_block_prints_no_such_page() -> None:
    assert build_view(las_palmas_context(about=None), "en")["about"] is None


GREEN_AND_HEAT_PAGES = {
    "green_cover": 12,
    "green_space_access": 13,
    "land_surface_temperature": 14,
    "heat_vulnerability": 15,
}


def test_a_project_without_them_skips_the_green_and_heat_pages() -> None:
    view = build_view(las_palmas_context(), "en")
    assert view["skipped_pages"] == [12, 13, 14, 15]


@pytest.mark.parametrize("name", GREEN_AND_HEAT_PAGES)
def test_each_page_prints_with_its_map(name: str) -> None:
    base = las_palmas_context()
    drawn = green_and_heat_maps()[name]
    context = base.model_copy(update={"maps": {**base.maps, name: drawn}})
    view = build_view(context, "en")
    assert GREEN_AND_HEAT_PAGES[name] not in view["skipped_pages"]
    assert len(view["skipped_pages"]) == 3


def test_the_green_and_heat_sentences_are_the_projects_own() -> None:
    base = las_palmas_context()
    stats = base.stats.model_copy(
        update={
            "green_cover": 19.8,
            "green_space_access": 42.3,
            "heat_most_vulnerable": 17.6,
            "hot_season_start": "2025-07-01",
            "hot_season_end": "2025-10-31",
        }
    )
    texts = build_view(base.model_copy(update={"stats": stats}), "en")["texts"]
    assert texts["overall_greenery_label"].startswith("19.8% of study region land")
    assert texts["green_space_accessibility_label"].startswith(
        "42.3% of the population"
    )
    assert texts["global_urban_heat_vulnerability_index_label"].startswith("17.6%")
    assert "(2025-07-01 to 2025-10-31)" in texts["land_surface_temperature_label"]


def _width(text: str, size: float) -> float:
    return F.text_widths((text,), ("DejaVu Sans",), size, ())[0]


def _tick_words(name: str, values: list[float], tag: str) -> list[str]:
    cells = [
        (shapely.box(100 * i, 0, 100 * i + 100, 100), v) for i, v in enumerate(values)
    ]
    drawn = F.report_map(name, cells, None)
    kind = F.MAP_KINDS[name]
    bar = F.colour_bar(kind, drawn)
    return list(_tick_labels(Catalogue(tag), name, kind, drawn, bar))


def test_breaks_are_written_with_the_decimals_that_tell_them_apart() -> None:
    density = [0.0, 2000.0, 4000.0, 6000.0, 8000.0, 10000.0]
    assert _tick_words("population_density", density, "en") == [
        "2,000",
        "4,000",
        "6,000",
        "8,000",
    ]
    close = [1.0, 1.1, 1.2, 1.3, 1.4, 1.5]
    words = _tick_words("population_density", close, "en")
    assert words == ["1.1", "1.2", "1.3", "1.4"]


@pytest.mark.parametrize("wide", [3, 5, 8, 10, 20, 60])
@pytest.mark.parametrize("name", ["population_density", "land_surface_temperature"])
def test_labels_under_a_narrow_citys_colour_bar_do_not_touch(
    name: str, wide: int
) -> None:
    """A map 24 squares high and ``wide`` across: labels are left out until those
    printed are apart."""
    cells = [
        (
            shapely.box(100 * x, 100 * y, 100 * x + 100, 100 * y + 100),
            (x * 24 + y) * 20000 / (wide * 24),
        )
        for x in range(wide)
        for y in range(24)
    ]
    drawn = F.report_map(name, cells, None, criteria=5700.0)
    base = las_palmas_context()
    context = base.model_copy(update={"maps": {**base.maps, name: drawn}})
    element = next(e for e, (n, _) in _MAPS.items() if n == name)
    figure = build_view(context, "en")["figures"][element]
    marks = sorted(
        (t["x"], _width(t["body"], t["size"]))
        for t in figure["texts"]
        if re.fullmatch(r"[\d,.]+", t["body"])
    )
    assert marks
    assert len(marks) == 4 or wide < 20
    for (x, w), (next_x, next_w) in pairwise(marks):
        assert x + w / 2 < next_x - next_w / 2


@pytest.mark.parametrize("criteria", [1.0, 1e6])
def test_the_target_stays_on_the_page_at_either_end_of_the_colour_bar(
    criteria: float,
) -> None:
    cells = [(shapely.box(100 * i, 0, 100 * i + 100, 3000), 10.0 + i) for i in range(9)]
    drawn = F.report_map("population_density", cells, None, criteria=criteria)
    base = las_palmas_context()
    maps = {**base.maps, "population_density": drawn}
    view = build_view(base.model_copy(update={"maps": maps}), "en")
    figure = view["figures"]["local_nh_population_density"]
    (target,) = [t for t in figure["texts"] if t["body"] == "target threshold"]
    half = _width(target["body"], target["size"]) / 2
    assert half <= target["x"] <= figure["size"][0] - half


@pytest.mark.parametrize(
    ("tag", "text"), [("en", "30.0"), ("en-US", "86.0"), ("es", "30,0")]
)
def test_temperature_follows_the_reports_locale(tag: str, text: str) -> None:
    assert _tick_words("land_surface_temperature", [30.0], tag) == [text]


def test_the_temperature_map_names_its_unit_under_the_colour_bar() -> None:
    base = las_palmas_context()
    maps = {**base.maps, **green_and_heat_maps()}
    view = build_view(base.model_copy(update={"maps": maps}), "en")
    words = [t["body"] for t in view["figures"]["land_surface_temperature"]["texts"]]
    assert "Land Surface Temperature (°C)" in words
    words = [
        t["body"]
        for t in view["figures"]["global_urban_heat_vulnerability_index"]["texts"]
    ]
    assert {"Low", "High", "Heat vulnerability"} <= set(words)


def test_only_a_project_with_imagery_cites_it() -> None:
    base = las_palmas_context()
    assert "Satellite imagery" not in build_view(base, "en")["texts"]["citations"]
    citations = base.citations.model_copy(update={"imagery": "Turner et al."})
    context = base.model_copy(update={"citations": citations})
    assert (
        "Satellite imagery and heat data: Turner et al."
        in build_view(context, "en")["texts"]["citations"]
    )


def test_the_about_page_states_the_imagery_runs_inputs() -> None:
    imagery = ReportImagery(
        green_year=2025,
        green_scenes=98,
        hot_season=("2025-07-01", "2025-10-31"),
        landsat_scenes=30,
        sentinel2_scenes=36,
        climate_zones="v3.0.0",
        age_structure="R2025A, 2025",
        deprivation=None,
    )
    about = las_palmas_about().model_copy(update={"imagery": imagery})
    view = build_view(las_palmas_context(about=about), "en")
    [body] = [
        item["body"]
        for item in view["about"]["items"]
        if item["label"] == "Green space and urban heat inputs"
    ]
    assert body.splitlines() == [
        "Sentinel-2 L2A 2025: 98 scenes",
        "2025-07-01 to 2025-10-31: Landsat 8, 30 scenes; Sentinel-2 L2A, 36 scenes",
        "Local climate zones: v3.0.0; WorldPop age structure: R2025A, 2025; "
        "SHDI and IMR: Not recorded",
    ]


@pytest.mark.parametrize("path", sorted(MESSAGES.glob("*.json")), ids=lambda p: p.stem)
def test_every_language_can_fill_the_green_and_heat_phrases(path: Path) -> None:
    """Translated phrases that kept English's placeholders: these went unused until
    the pages arrived, and eight languages had renamed or lost one."""
    if path.stem.endswith(".review"):
        return
    english = json.loads((MESSAGES / "en.json").read_text("utf-8"))
    messages = json.loads(path.read_text("utf-8"))
    for key in (
        "land_surface_temperature",
        "land_surface_temperature_label",
        "overall_greenery_label",
        "green_space_accessibility_label",
        "global_urban_heat_vulnerability_index_label",
    ):
        assert set(re.findall(r"{(.+?)}", messages[key])) == set(
            re.findall(r"{(.+?)}", english[key])
        ), key


def _area_view(
    name: str, tag: str = "en", *, overlapping: bool = False
) -> dict[str, Any]:
    """The view of a report whose ``name`` map is drawn by area."""
    import shapely

    base = las_palmas_context()
    areas = [
        (shapely.box(1_810_000, 977_000, 1_811_000, 978_000), 12.0),
        (shapely.box(1_811_000, 977_000, 1_812_000, 978_000), 48.0),
    ]
    drawn = F.report_map(name, areas, None, by_areas=True, overlapping=overlapping)
    context = base.model_copy(update={"maps": {**base.maps, name: drawn}})
    return build_view(context, tag)


@pytest.mark.parametrize("name", ["population_density", "intersection_density"])
def test_a_one_area_density_map_has_a_scale(name: str) -> None:
    """One area gives one value: the scale widens, it does not divide by zero."""
    import shapely

    base = las_palmas_context()
    one = [(shapely.box(1_810_000, 977_000, 1_811_000, 978_000), 30.0)]
    drawn = F.report_map(name, one, None, by_areas=True)
    context = base.model_copy(update={"maps": {**base.maps, name: drawn}})
    assert build_view(context, "en")["figures"]


@pytest.mark.parametrize(
    ("name", "element", "heading"),
    [
        (
            "population_density",
            "local_nh_population_density",
            "Residents per km² of each area",
        ),
        (
            "intersection_density",
            "local_nh_intersection_density",
            "Street intersections per km² of each area",
        ),
    ],
)
def test_the_area_density_maps_are_titled_by_area(
    name: str, element: str, heading: str
) -> None:
    view = _area_view(name)
    key = _MAPS[element][1]
    assert view["texts"][key] == heading
    assert view["figures"][element]["layers"][-2]["alt"] == heading
    grid = build_view(las_palmas_context(), "en")
    assert grid["texts"][key].startswith("Neighbourhood ")
    assert _area_view(name, "es")["texts"][key].endswith("de cada área")


@pytest.mark.parametrize(
    ("name", "element", "caption"),
    [
        ("public_transport", "pct_access_500m_pt.jpg", set()),
        ("public_open_space", "pct_access_500m_public_open_space_large_score", set()),
        ("green_space_access", "green_space_accessibility", set()),
        (  # its caption says what is shared
            "heat_vulnerability",
            "global_urban_heat_vulnerability_index",
            {"Residents in the most vulnerable class"},
        ),
    ],
)
def test_the_area_share_maps_read_in_percent_of_residents(
    name: str, element: str, caption: set[str]
) -> None:
    """By area these maps are shares of residents: ticks are percentages, not the
    grid maps' words."""
    words = {t["body"] for t in _area_view(name)["figures"][element]["texts"]}
    assert {"20%", "40%", "60%", "80%"} | caption <= words
    assert not {"No", "Yes", "Low", "High", "Heat vulnerability"} & words


def _areas_note(tag: str, **fields: object) -> str | None:
    areas = ReportAreas(
        **{
            "count": 4,
            "adds_up": True,
            "shortfall": None,
            "areas_population": 1_000_000.0,
            "region_population": 1_000_000.0,
        }
        | fields
    )
    context = las_palmas_context(about=las_palmas_about(), areas=areas)
    items = build_view(context, tag)["about"]["items"]  # type: ignore[index]
    labels = {item["label"]: item["body"] for item in items}
    return labels.get("Áreas" if tag == "es" else "Areas")


_HATCHED = {
    "en": " Hatched areas have no value on a map, for example because no one lives "
    "there.",
    "es": " Las áreas rayadas no tienen valor en un mapa, por ejemplo porque nadie "
    "vive allí.",
}


def _short(reason: str, population: float) -> dict[str, object]:
    return {"adds_up": False, "shortfall": reason, "areas_population": population}


def _areas_total(tag: str, **fields: object) -> str:
    """The areas note before its closing sentence on the grey areas."""
    note = _areas_note(tag, **fields)
    assert note is not None and note.endswith(_HATCHED[tag])
    return note.removesuffix(_HATCHED[tag])


@pytest.mark.parametrize(
    ("tag", "fields", "start", "end"),
    [
        (
            "en",
            {},
            "The figures are reported for 4 areas. ",
            "Their residents add up to the city's.",
        ),
        ("es", {}, "Las cifras se presentan para 4 áreas. ", ""),
        # one area, not 1 areas
        (
            "en",
            {"count": 1},
            "The figures are reported for 1 area. ",
            "Its residents add up to the city's.",
        ),
        ("es", {"count": 1}, "Las cifras se presentan para 1 área. ", ""),
        # a total not yet computed claims nothing: neither adding up nor short
        (
            "en",
            {"adds_up": False, "region_population": None},
            "The figures are reported for 4 areas.",
            None,
        ),
        (
            "en",
            {"adds_up": False, "count": 1},
            "The figures are reported for 1 area.",
            None,
        ),
        ("es", {"adds_up": False}, "Las cifras se presentan para 4 áreas.", None),
        (
            "en",
            _short("overlap", 1_200_000.0),
            "The figures are reported for 4 areas. ",
            "Their residents number 1,200,000, the city's 1,000,000: the areas "
            "overlap, so people in shared parts count in each.",
        ),
        (
            "en",
            _short("edge_slivers", 1_000_100.0),
            "The figures are reported for 4 areas. ",
            "Their residents number 1,000,100, the city's 1,000,000: thin slivers "
            "along shared edges count their residents in both areas.",
        ),
        (
            "es",
            _short("edge_slivers", 1_000_100.0),
            "",
            "las franjas finas a lo largo de los bordes compartidos cuentan a sus "
            "residentes en ambas áreas.",
        ),
        (
            "en",
            _short("partial", 800_000.0),
            "The figures are reported for 4 areas. ",
            "Their residents number 800,000, the city's 1,000,000: the areas leave "
            "part of the city out.",
        ),
        (
            "en",
            _short("border_cells_whole", 900_000.0),
            "The figures are reported for 4 areas. ",
            "Their residents number 900,000, the city's 1,000,000: under legacy "
            "GHSCI 4.16 the city counts every grid cell that touches it whole, so it "
            "includes people the areas leave out.",
        ),
        (
            "es",
            _short("border_cells_whole", 900_000.0),
            "",
            "así que incluye personas que las áreas dejan fuera.",
        ),
    ],
)
def test_the_areas_note_says_what_their_residents_add_up_to(
    tag: str, fields: dict[str, object], start: str, end: str | None
) -> None:
    """An English note is asserted whole, a Spanish one by its ends; ``end`` None:
    nothing follows the count."""
    note = _areas_total(tag, **fields)
    if tag == "en" or end is None:
        assert note == start + (end or "")
    else:
        assert note.startswith(start) and note.endswith(end)


@pytest.mark.parametrize("name", ["walkability", "heat_vulnerability"])
def test_a_map_of_overlapping_areas_has_a_note_and_no_colour_bar(name: str) -> None:
    """Outlines only: the note takes the colour bar's place; no ticks, caption or
    target are printed, and the overlay draws no bar."""
    view = _area_view(name, overlapping=True)
    element = next(e for e, (n, _) in _MAPS.items() if n == name)
    figure = view["figures"][element]
    words = {t["body"] for t in figure["texts"]}
    assert "These areas overlap, so the map shows outlines only." in words
    assert not {"Low", "Average", "High", "20%", "80%"} & words
    assert "<rect" not in figure["layers"][-1]["svg"]
    filled = _area_view(name)["figures"][element]
    assert "<rect" in filled["layers"][-1]["svg"]


@pytest.mark.parametrize(
    ("method", "deprivation"),
    [("legacy_ee", "GUHVI assets, Earth Engine"), ("legacy_open", "GRDI v1")],
)
def test_the_about_page_counts_each_scene_once_and_names_the_deprivation_layers(
    monkeypatch: pytest.MonkeyPatch, method: str, deprivation: str
) -> None:
    """Earth Engine names a Landsat scene once per collection it is read from (surface
    temperature, top-of-atmosphere); the report counts scenes. SHDI and IMR come from
    GRDI under ``legacy_open`` and from legacy's GUHVI assets under ``legacy_ee``."""
    from types import SimpleNamespace

    from ghsci.reports import about

    details = {
        "method": method,
        "hot_season": ["2025-07-01", "2025-11-01"],
        "scene_ids": {
            "landsat_hot_season": {
                "lst": ["LC08_a", "LC08_b"],
                "toa": ["LC08_a", "LC08_b"],
            },
            "s2_hot_season": {"s2": ["S2_a"]},
        },
        "inputs": {"lcz": "zenodo", "grdi": True},
        "grdi": {"version": "v1", "missing_files": []},
    }
    row = SimpleNamespace(slot_name="urban_heat")
    backend = SimpleNamespace(source_catalog=SimpleNamespace(list=lambda: [row]))
    monkeypatch.setattr(
        about, "run_of", lambda b, r, g: SimpleNamespace(details_json=details)
    )
    imagery = about._imagery(backend, "gen")
    assert imagery is not None
    assert (imagery.landsat_scenes, imagery.sentinel2_scenes) == (2, 1)
    assert imagery.deprivation == deprivation
    view = build_view(
        las_palmas_context(
            about=las_palmas_about().model_copy(update={"imagery": imagery})
        ),
        "en",
    )
    [body] = [
        item["body"]
        for item in view["about"]["items"]
        if item["label"] == "Green space and urban heat inputs"
    ]
    assert f"SHDI and IMR: {deprivation}" in body


def test_the_heat_run_method_is_what_the_run_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from ghsci.reports import about

    heat = SimpleNamespace(slot_name="urban_heat")
    green = SimpleNamespace(slot_name="greenness")
    backend = SimpleNamespace(
        source_catalog=SimpleNamespace(list=lambda: [green, heat])
    )
    details = {"urban_heat": {"method": "legacy_open"}, "greenness": {"year": 2025}}
    monkeypatch.setattr(
        about,
        "run_of",
        lambda b, r, g: SimpleNamespace(details_json=details[r.slot_name]),
    )
    assert about.heat_run_method(backend, "gen") == "legacy_open"
    monkeypatch.setattr(about, "run_of", lambda b, r, g: None)
    assert about.heat_run_method(backend, "gen") is None


def test_the_about_page_states_when_the_data_was_retrieved() -> None:
    from ghsci.reports.about import retrieval_days

    def entry(role: str, title: str, day: str) -> dict[str, object]:
        return {
            "role": role,
            "dataset": {"title": title},
            "completed_at": f"{day}T10:00:00Z",
            "sources": {"": {"resolved_at": f"{day}T10:00:00Z", "metadata": {}}},
            "parameters": {},
            "details": {},
            "files": [],
            "standardized_asset": None,
        }

    days = retrieval_days(
        {
            "inputs": [
                entry("region", "Study region boundary", "2026-10-01"),
                entry("ndvi_year", "Sentinel-2", "2026-12-17"),
                entry("landsat_hot_season", "Landsat 8", "2026-12-17"),
                entry("osm", "OpenStreetMap", "2026-10-06"),
            ]
        },
        {},
    )
    label = "Data retrieved"
    items = {i["label"]: i["body"] for i in _about("en", retrieved=days)["items"]}  # type: ignore[attr-defined]
    # Not the study area: the project's owner drew it.
    assert items[label] == (
        "2026-10-06: OpenStreetMap; 2026-12-17: Sentinel-2, Landsat 8"
    )
    assert label not in {i["label"] for i in _about("en")["items"]}  # type: ignore[attr-defined]
