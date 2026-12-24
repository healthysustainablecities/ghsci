"""ReportContext + language -> the view model the Typst template draws.

Every text on the spatial report's pages, built the way legacy GHSCI builds
it (``ghsci.py`` ``get_phrases`` :2980-3148, ``get_citations`` :3732-3782;
``_utils.py`` ``_pdf_insert_*`` :2603-3243, ``format_template_context``
:3314-3413), with the legacy defects the report register lists fixed:

- R-01: a narrative field left out uses the catalogue's text in that language,
  never another language's (legacy printed the English summary in es and ca);
- R-03 / R-11: figure numbers in the report's own digits and separators;
- R-04: a context heading whose text is empty is not printed;
- R-08: no double full stop after an author list that ends in one;
- R-09: the density thresholds the sentences name are the context's (the
  25-city reference), not constants;
- R-13: the PDF's title is in the report's language;
- R-15: the credits' year is the year the results were published;
- R-16: the maps' imagery is frozen with the results (``basemap.freeze``),
  credited on each map;
- R-18: map colours meet without seams (``figures.map_svg``);
- R-20: a destination the project has no value for is labelled "not
  evaluated" in the access profile without a "0.0%" beside it.

The "About these figures" page after legacy's twelve is ghsci's own
(``_about``): how the figures were made, from what and at what grain, and the
data credits of ``catalog.attribution``.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Callable, Sequence
from datetime import UTC
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from ghsci.catalog.attribution import Credit
from ghsci.i18n import BASE_LOCALE, Catalogue
from ghsci.reports import figures as F
from ghsci.reports.context import (
    MapName,
    ReportAbout,
    ReportAreas,
    ReportContext,
    ReportImagery,
    ReportMap,
    ReportPicture,
)

TEMPLATE = "spatial"

# Legacy's study citations for the spatial report (ghsci.py :3732-3765), in
# its order: the series site, the spatial indicators study, the thresholds
# study, the software. References, so never translated.
_SITE = "https://www.healthysustainablecities.org"
_SPATIAL_CITATION = (
    "Boeing G, Higgs C, Liu S, Giles-Corti B, Sallis JF, Cerin E, et al. Using open "
    "data and open-source software to develop spatial indicators of urban design and "
    "transport features for achieving healthy and sustainable cities. The Lancet "
    "Global Health. 2022;10(6):e907-e18. https://doi.org/10.1016/S2214-109X(22)00072-9."
)
_THRESHOLDS_CITATION = (
    "Cerin E, Sallis JF, Salvo D, Hinckson E, Conway TL, Owen N, et al. Determining "
    "thresholds for spatial urban design and transport features that support walking "
    "to create healthy and sustainable cities: findings from the IPEN Adult study. "
    "The Lancet Global Health. 2022;10(6):e895-e906. "
    "https://doi.org/10.1016/S2214-109X(22)00068-7 "
)
_SOFTWARE_CITATION = (
    "Higgs C, Lowe M, Giles-Corti B, Boeing G, Delclòs-Alió X, Puig-Ribera A, et al. "
    "Global Healthy and Sustainable City Indicators: Collaborative development of an "
    "open science toolkit for calculating and reporting on urban indicators "
    "internationally. Environment and Planning B: Urban Analytics and City Science. "
    "2024;52(5):23998083241292102. https://doi.org/10.1177/23998083241292102."
)
_SERIES_CITATION = (
    "Higgs, C., Resendiz, E., Lowe, M., Salvo, D., Hinckson, E., Adlakha, D., Liu, S., "
    "Boeing, G., Cerin, E., Schipperijn, J., Schifanella, R., Sallis, J., Heikinheimo, "
    "V., Arundel, J., Vernez Moudon, A., Giles-Corti, B. (Eds.) (2023-). 1000 Cities "
    "Challenge report series. Global Observatory of Healthy and Sustainable Cities."
)
_SERIES_DOI = "https://doi.org/10.6084/m9.figshare.c.8339173"
_EDITOR_NAMES = "Carl Higgs, Eugen Resendiz, Melanie Lowe and Deborah Salvo"
_OBSERVATORY = "Global Observatory of Healthy and Sustainable Cities"

# The four context blocks of the introduction page, in legacy's order: the
# heading's message key and the narrative field that replaces its blurb.
_CONTEXT = (
    ("city_context", "city_context"),
    ("demographics_and_health_equity", "demographics_and_health_equity"),
    ("environmental_disaster_context", "environmental_disaster_context"),
    ("additional_context", "additional_context"),
)
# Legacy's layout element names for those blocks (the sheet's names).
_CONTEXT_ELEMENT = {
    "city_context": "City context",
    "demographics_and_health_equity": "Demographics and health equity",
    "environmental_disaster_context": "Environmental disaster context",
    "additional_context": "Additional context",
}

# Elements moved for right-to-left languages (_utils.py RTL_ELEMENT_SHIFTS
# :2193-2223), in mm.
_RTL_SHIFTS: dict[str, dict[str, float]] = {
    "Low": {"dx": -18},
    "study region legend patch a": {"dx": 46},
    "study region legend patch b": {"dx": 46},
    "study region legend patch c": {"dx": 50},
}

_ASSETS = "assets/"

#: Font stacks by script: the page font first, then fallbacks for text in
#: another script (a Latin city name in a Persian report). Page text is set
#: in DejaVu Sans Condensed; figure text in regular DejaVu Sans, as legacy's
#: matplotlib draws it (``report.typ`` picks the width).
#: ``(texts, size)`` -> their widths in points, as figure text in the report's fonts.
Measure = Callable[[tuple[str, ...], float], tuple[float, ...]]

#: A deployment's Chinese and Japanese fonts (``deploy/install-report-fonts.sh``)
#: close every stack: a city, an author or a timetable named in those scripts
#: prints in any language's report. A family that is not installed is skipped.
_CJK = ("Noto Sans SC", "Noto Sans TC", "Noto Sans JP")
FONT_STACKS: dict[str, list[str]] = {
    script: list(dict.fromkeys([*first, *_CJK]))
    for script, first in {
        "Latn": ["DejaVu Sans", "Vazirmatn"],
        "Arab": ["Vazirmatn", "DejaVu Sans"],
        "Hans": ["DejaVu Sans", "Noto Sans SC", "Vazirmatn"],
        "Hant": ["DejaVu Sans", "Noto Sans TC", "Vazirmatn"],
        "Jpan": ["DejaVu Sans", "Noto Sans JP", "Vazirmatn"],
    }.items()
}


@cache
def _keyed_elements() -> tuple[tuple[str, str], ...]:
    """(element name, message key) for every layout element whose text is a
    catalogue phrase (legacy ``format_pages`` :2347-2360)."""
    text = (
        resources.files(__package__)
        .joinpath("templates", TEMPLATE, "layout.yaml")
        .read_text("utf-8")
    )
    elements = yaml.safe_load(text)["elements"]
    return tuple(dict.fromkeys((e["name"], e["key"]) for e in elements if "key" in e))


def build_view(
    context: ReportContext, tag: str, *, font_paths: Sequence[Path] = ()
) -> dict[str, Any]:
    """The template's view model for ``context`` in language ``tag``.

    ``font_paths``: the font directories a deployment adds (its CJK fonts), the
    same the PDF is rendered with, so figure text is measured in the fonts that
    set it."""
    cat = Catalogue(tag)
    narrative = context.reporting.languages.get(tag)
    ready = context.reporting.publication_ready
    city = (
        narrative.name if narrative and narrative.name else None
    ) or context.city_name
    country = (narrative.country if narrative and narrative.country else None) or (
        cat.locale.territories.get(context.country_code or "", "")
    )
    year = cat.number(context.year, "0")
    draft = cat.t("draft_only_header_warning")
    title_line1 = cat.t("title_series_line1")
    title_line2 = cat.t("spatial_indicators")
    title_city = cat.t("title_city", city_name=city, country=country, year=year)
    if not ready:
        title_city = f"{title_city} ({draft})"
    words = {"city_name": city, "country": country, "year": year}

    # Phrase elements first; the computed texts below replace the ones legacy
    # also computes.
    texts: dict[str, str] = {
        name: _try(cat, key, **words) for name, key in _keyed_elements()
    }
    texts |= {
        "city_name": city,
        "country": country,
        "year": year,
        "title_series_line1": title_line1,
        "title_series_line2": title_line2,
        "disclaimer": "" if ready else cat.t("disclaimer"),
        "title_city": title_city,
        "introduction": cat.t("spatial_intro", **words),
        "access_profile_text": cat.t(
            "access_profile_text", distance=_profile_distance(cat, context)
        ),
        "citations": _citations(cat, context, words),
        "study_region_context_caption": cat.t("study_region_context_caption", **words),
        "summary_spatial": (
            narrative.summary_spatial
            if narrative and narrative.summary_spatial
            else cat.t("summary_spatial")
        ),
        "citation_doi": _citation_doi(
            cat, context, title_line1, title_city, title_line2, ready
        ),
    }
    texts |= _context_blocks(cat, context, words)
    texts |= _legend_texts(cat, context)
    texts |= _stat_sentences(cat, context, words)
    for percent in (0, 20, 40, 60, 80, 100):
        texts[f"pct_{percent}"] = cat.percent(percent, 0)

    images = _static_images(cat, context)
    hidden: list[str] = []
    for picture, element, alt_element, credit in (
        (context.cover_image, "hero_image_1", "hero_alt_1", "Image 1 credit"),
        (context.introduction_image, "hero_image_2", "hero_alt", "Image 2 credit"),
    ):
        if picture is None:
            # legacy prints its request for a photograph in the empty space
            texts[alt_element] = cat.t("hero_alt")
            continue
        images[element] = {"src": F.picture_file(picture), "alt": _alt(picture, city)}
        texts[credit] = picture.credit
        hidden.append(alt_element)

    figures: dict[str, Any] = {}
    if context.access_profile:
        figures["access_profile"] = _access_profile(cat, context, city)
    fonts = tuple(FONT_STACKS[_script(cat)])

    def measure(texts: tuple[str, ...], size: float) -> tuple[float, ...]:
        return F.text_widths(texts, fonts, size, font_paths)

    if context.study_region is not None:
        figures["study_region_context"] = _study_region(
            cat, context, measure, texts["study_region_context_caption"]
        )
    for element, (name, heading) in _MAPS.items():
        if name in context.maps:
            drawn = context.maps[name]
            if drawn.by_areas and name in _AREA_HEADINGS:
                texts[heading] = cat.t(_AREA_HEADINGS[name])
            figures[element] = _map(cat, name, drawn, measure, texts[heading])

    shifts: dict[str, dict[str, float]] = {}
    if len(title_line2) > 70:  # check_and_update_report_title_layout :2370-2384
        shifts |= {"1:title_series_line1": {"dy": 8}, "1:disclaimer": {"dy": 8}}
    if cat.direction == "rtl":
        shifts |= _RTL_SHIFTS

    return {
        "lang": cat.locale.language,
        "region": cat.locale.territory
        if cat.locale.territory and len(cat.locale.territory) == 2
        else None,
        "dir": cat.direction,
        "fonts": FONT_STACKS[_script(cat)],
        "title": f"{title_line1}: {title_city} — {title_line2}",
        "author": cat.t("title_author"),
        "keywords": [],
        # Legacy (fpdf2, WORD wrap) breaks lines only between words. Kept for
        # Latin script; CJK wraps by character in legacy (its fonts sheet), and
        # boxing words would break the bidirectional order of mixed RTL text.
        "keep_words": _script(cat) == "Latn",
        "texts": {name: text for name, text in texts.items() if text is not None},
        "images": images,
        "figures": figures,
        "hidden": hidden,
        "skipped_pages": [
            page for page, name in _OPTIONAL_PAGES.items() if name not in context.maps
        ],
        "shifts": shifts,
        "timestamp": int(context.created_at.timestamp()),
        "about": _about(cat, context.about, context.areas)
        if context.about is not None
        else None,
    }


def _distance(cat: Catalogue, distances_m: Sequence[int]) -> str:
    """The metres a share was scored at: "500", or "500–800" where its sources (or a
    figure's bars) were given different ones."""
    ends = sorted({min(distances_m), max(distances_m)})
    return "–".join(cat.number(metres) for metres in ends)


def _profile_distance(cat: Catalogue, context: ReportContext) -> str:
    """``_distance`` over the access profile's evaluated bars."""
    metres = [
        m
        for bar in context.access_profile
        if bar.value is not None
        for m in bar.distances_m
    ]
    return _distance(cat, metres or [500])


def _access_profile(
    cat: Catalogue, context: ReportContext, city: str
) -> dict[str, Any]:
    """The radar's text, placed on its figure (legacy ``Region.access_profile``,
    ``ghsci.py`` :3529-3729): each bar's label wrapped at 12 characters with its
    share, the axis values, the caption at the centre and the 25-city legend."""
    texts = []
    # a bar's own distance is named only where the bars' differ
    differ = (
        len(
            {
                tuple(b.distances_m)
                for b in context.access_profile
                if b.value is not None
            }
        )
        > 1
    )
    distance = _profile_distance(cat, context)
    for theta, bar in zip(F.RADAR_ANGLES, context.access_profile, strict=True):
        key: str = bar.destination
        if bar.value is None and f"{key}_not_evaluated" in cat.messages:
            key = f"{key}_not_evaluated"
        label = "\n".join(textwrap.wrap(cat.t(key), 12, break_long_words=False))
        if bar.destination == "large_public_open_space":
            label += f"\n({cat.unit(1.5, 'area-hectare', 'long')})"
        if differ and bar.value is not None:
            label += f"\n{_distance(cat, bar.distances_m)} m"
        if bar.value is not None:  # R-20
            share = cat.percent_pattern(bar.value)
            label = (
                f"{label[:-1]}; {share})"
                if label.endswith(")")
                else f"{label}\n({share})"
            )
        texts.append(_placed(label, F.radar_label_anchor(theta)))
    for r in (0, 50, 100):  # localised; legacy hard-codes "0%" etc. (R-03)
        texts.append(
            _placed(cat.percent(r, 0), F.radar_point(-0.1 * math.pi, r), backdrop=True)
        )
    centre = cat.t(
        "population_with_access_within_500m_to", city_name=city, distance=distance
    )
    texts.append(
        _placed(_rewrap(cat, centre, 13), F.radar_point(F.RADAR_ANGLES[0], -50))
    )
    cx, cy = F.RADAR_CENTRE
    size = [F.RADAR_WIDTH, F.RADAR_HEIGHT]
    return {
        "size": size,
        "layers": [
            {
                "src": F.ACCESS_PROFILE_SVG,
                "box": [0, 0, *size],
                "alt": cat.t("access_profile_text", distance=distance),
            }
        ],
        "texts": texts,
        # matplotlib's legend, upper centre at (0.5, -0.15) of the axes, 5 pt
        # (its border pad) below that point
        "legend": {
            # the reference is always at 500 m: said where the bars are not
            "body": _rewrap(
                cat,
                cat.t("25_city_comparison")
                + ("" if distance == cat.number(500) else f" ({cat.number(500)} m)"),
                80,
            ),
            "x": cx,
            "y": cy + 1.3 * F.RADAR_RADIUS + 5,
            "size": 10,
        },
    }


# The maps' layout elements: the map drawn there and the heading naming it
# (the map's alternative text).
_MAPS = {
    "all_cities_walkability": (
        "walkability",
        "Neighbourhood walkability relative to 25 cities internationally",
    ),
    "local_nh_population_density": (
        "population_density",
        "Neighbourhood population density (per km²)",
    ),
    "local_nh_intersection_density": (
        "intersection_density",
        "Neighbourhood intersection density (per km²)",
    ),
    "pct_access_500m_pt.jpg": ("public_transport", "pt_header"),
    "pct_access_500m_public_open_space_large_score": (
        "public_open_space",
        "pos_header",
    ),
    "overall_greenery": ("green_cover", "green_space_header"),
    "green_space_accessibility": ("green_space_access", "lpugs_header"),
    "land_surface_temperature": (
        "land_surface_temperature",
        "urban_heat_exposure_header",
    ),
    "global_urban_heat_vulnerability_index": ("heat_vulnerability", "guhvi_header"),
}

#: A density map drawn by area is each area's gross density, not a neighbourhood's: its
#: heading says so.
_AREA_HEADINGS: dict[MapName, str] = {
    "population_density": "area_population_density_heading",
    "intersection_density": "area_intersection_density_heading",
}

#: A page printed only for a project with its map, as legacy's ``spatial_ee`` sheet
#: prints these for a project with Earth Engine. A project with neither family has
#: legacy's twelve pages.
_OPTIONAL_PAGES: dict[int, MapName] = {
    12: "green_cover",
    13: "green_space_access",
    14: "land_surface_temperature",
    15: "heat_vulnerability",
}

#: Countries that read temperature in Fahrenheit (legacy ``_utils.py`` :1656-1662).
_FAHRENHEIT = frozenset({"US", "BS", "FM", "KY", "PW"})


def _map(
    cat: Catalogue, name: str, drawn: ReportMap, measure: Measure, alt: str
) -> dict[str, Any]:
    """A map with its colour bar, scale bar and north arrow, laid out as
    matplotlib lays out legacy's (``figures.map_layout``), with legacy's text:
    the tick labels (the report's own numbers, R-11), the scale bar's length,
    the north arrow's letter and a threshold map's target."""
    kind = F.map_kind(name, drawn.by_areas)
    colour_bar = F.colour_bar(kind, drawn)
    # by area, the share of residents in the most vulnerable class
    vulnerable_share = drawn.by_areas and name == "heat_vulnerability"
    labels = _tick_labels(cat, name, kind, drawn, colour_bar)
    north = cat.t("north_arrow")
    target = cat.t("target_threshold")
    # On a narrow map every second break is labelled, or every third, so that no two
    # labels touch.
    for step in range(1, len(labels) + 1):
        shown = labels if step == 1 else _every(labels, step)
        widths = [
            w if text else 0.0
            for text, w in zip(shown, measure(shown, 12), strict=True)
        ]
        layout = F.map_layout(
            drawn.extent,
            kind,
            colour_bar,
            tick_widths=widths,
            north_width=measure((north,), 14)[0],
            target_width=measure((target,), 11)[0],
        )
        between = layout.colour_bar[2] / (colour_bar.high - colour_bar.low)
        if drawn.breaks is None or kind.low_to_high:
            break
        if max(widths) + _LABEL_GAP <= step * between:
            break
    bar = F.scale_bar_at(
        drawn.extent,
        layout,
        lambda number, unit: measure((cat.unit(number, unit),), 12)[0],
    )
    x, y, w, h = layout.colour_bar

    # A map of outlines only (the areas overlap) has no colour bar: its note
    # takes the bar's place.
    texts = (
        [_placed(cat.t("areas_overlap_map_note"), (x + w / 2, y), 12, va="top")]
        if drawn.outlines_only
        else [
            _placed(text, (x + colour_bar.along(t) * w, y + h + 7), 12, va="top")
            for t, text in zip(colour_bar.ticks, shown, strict=True)
            if text
        ]
    )
    texts.append(
        _placed(
            cat.unit(bar.number, bar.unit),
            (bar.centre, bar.y + 2 * layout.scale + 2),
            12,
            va="top",
        )
    )
    texts.append(
        _placed(north, (layout.ax[0] + 1.03 * layout.ax[2], layout.ax[1]), 14, va="top")
    )
    if kind.captioned and not drawn.outlines_only:
        caption = (
            cat.t("guhvi_area_caption")
            if vulnerable_share
            else cat.t("guhvi_caption")
            if name == "heat_vulnerability"
            else cat.t("land_surface_temperature", units=_temperature_unit(cat))
        )
        texts.append(_placed(caption, (x + w / 2, y + h + 21), 12, va="top"))
    if colour_bar.target is not None and not drawn.outlines_only:
        # 1.5 bar heights, 1 mm up
        at = (x + colour_bar.along(colour_bar.target) * w, y - 0.5 * h - F.PT_PER_MM)
        texts.append(_placed(target, at, 11))
    overlay = F.map_overlay_svg(
        layout, None if drawn.outlines_only else colour_bar, bar
    )
    size = [F.MAP_WIDTH, F.MAP_HEIGHT]
    layers = [
        {"src": F.map_file(name), "box": list(layout.ax), "alt": alt},
        {"svg": overlay, "box": [0, 0, *size], "alt": None},
    ]
    if drawn.basemap is not None:
        layers.insert(
            0,
            {"src": F.basemap_file(drawn.basemap), "box": list(layout.ax), "alt": None},
        )
        ax_x, ax_y, ax_w, ax_h = layout.ax
        # the imagery's credit in the map's corner: 6 pt, white at 70%,
        # wrapped at 60 characters (``_utils.py`` :1075-1088)
        texts.append(
            _placed(
                "\n".join(textwrap.wrap(drawn.basemap.attribution, 60)),
                (ax_x + 0.01 * ax_w, ax_y + 0.99 * ax_h),
                6,
                va="bottom",
                ha="left",
                fill="#ffffff",
                opacity=0.7,
            )
        )
    return {"size": size, "layers": layers, "texts": texts}


#: The least space between two labels under a colour bar, pt.
_LABEL_GAP = 4.0


def _every(labels: Sequence[str], step: int) -> tuple[str, ...]:
    return tuple(text if i % step == 0 else "" for i, text in enumerate(labels))


def _tick_labels(
    cat: Catalogue, name: str, kind: F.MapKind, drawn: ReportMap, bar: F.ColourBar
) -> tuple[str, ...]:
    """The words or numbers under a colour bar's ticks."""
    if drawn.breaks is None:
        words = {-6.0: "low", 0.0: "average", 6.0: "high"}
        return tuple(cat.t(words[t]) if t in words else "" for t in bar.ticks)
    if kind.low_to_high:
        return (cat.t("low"), cat.t("high"))
    values = drawn.breaks or (drawn.data_min,)  # one class: the value it holds
    if kind.percent:
        return tuple(cat.percent(v, 0) for v in values)
    temperature = name == "land_surface_temperature"
    if temperature:
        values = tuple(_in_unit(cat, v) for v in values)
    # enough decimals that no two breaks read the same
    texts: tuple[str, ...] = ()
    for places in range(1 if temperature else 0, 4):
        pattern = "#,##0" + ("." + "0" * places if places else "")
        texts = tuple(cat.number(v, pattern) for v in values)
        if len(set(texts)) == len(texts):
            break
    return texts


def _temperature_unit(cat: Catalogue) -> str:
    return "°F" if cat.locale.territory in _FAHRENHEIT else "°C"


def _in_unit(cat: Catalogue, celsius: float) -> float:
    return celsius * 9 / 5 + 32 if _temperature_unit(cat) == "°F" else celsius


def _study_region(
    cat: Catalogue, context: ReportContext, measure: Measure, alt: str
) -> dict[str, Any]:
    """The study-region map (legacy ``study_region_map`` :3692-4011) with its
    scale bar, north arrow and the boundary sources under it. Legacy prints its
    scale bar and north arrow in English only (R-06)."""
    drawn = context.study_region
    assert drawn is not None
    bar = F.context_scale_bar(
        drawn,
        lambda number, unit: measure((cat.unit(number, unit),), 12)[0],
    )
    x, y, w, h = F.context_map_ax(drawn.extent)
    y = F.CONTEXT_MAP_HEIGHT - y - h  # top left
    scale = w / (drawn.extent[2] - drawn.extent[0])
    tip_x, tip_y = F.context_north_tip(drawn.extent)
    texts = [
        _placed(
            cat.unit(bar.number, bar.unit),
            (bar.centre, bar.y + 2 * scale + 2),
            12,
            va="top",
        ),
        _placed(cat.t("north_arrow"), (tip_x, tip_y - 14 - F.PT_PER_MM), 14, va="top"),
    ]
    credits = []
    if context.boundary_sources:
        # legacy's words; no language has them translated
        credits.append(f"Study region boundary: {'; '.join(context.boundary_sources)}")
    if drawn.basemap is not None:
        credits.append(drawn.basemap.attribution)
    if credits:
        # wrapped to the map's width at 0.05 in a character, 60 at least,
        # hanging one empty line below the map
        lines = textwrap.wrap(" | ".join(credits), max(60, int(w / 72 / 0.05)))
        texts.append(
            _placed(
                "\n".join(lines),
                (x, y + h + 1.2 * 7),
                7,
                va="top",
                ha="left",
                halo=True,
            )
        )
    size = [F.CONTEXT_MAP_WIDTH, F.CONTEXT_MAP_HEIGHT]
    layers = [
        {"src": F.STUDY_REGION_SVG, "box": [x, y, w, h], "alt": alt},
        {"svg": F.context_overlay_svg(drawn, bar), "box": [0, 0, *size], "alt": None},
    ]
    if drawn.basemap is not None:
        layers.insert(
            0, {"src": F.basemap_file(drawn.basemap), "box": [x, y, w, h], "alt": None}
        )
    return {"size": size, "layers": layers, "texts": texts}


def _placed(
    body: str,
    at: tuple[float, float],
    size: float = 10,
    backdrop: bool = False,
    va: str = "center",
    ha: str = "center",
    halo: bool = False,
    fill: str = "#000000",
    opacity: float = 1.0,
) -> dict[str, Any]:
    """A figure text centred on ``at`` (figure points, origin top left), or
    hanging from it (``va="top"``), standing on it (``va="bottom"``) or
    starting at it (``ha="left"``); a halo is matplotlib's white outline at 50%
    under it (2 pt)."""
    return {
        "body": body,
        "x": at[0],
        "y": at[1],
        "size": size,
        "backdrop": backdrop,
        "va": va,
        "ha": ha,
        "halo": halo,
        "fill": fill,
        "opacity": opacity,
    }


def _rewrap(cat: Catalogue, text: str, width: int) -> str:
    """Legacy's ``mpl_text(..., wrap_width, rewrap=True)``: line breaks become
    spaces and the text is wrapped again, never inside a word (nor at a hyphen
    in a right-to-left language)."""
    lines = textwrap.wrap(
        text,
        width,
        break_long_words=False,
        break_on_hyphens=cat.direction != "rtl",
    )
    return "\n".join(lines)


def _script(cat: Catalogue) -> str:
    from babel.core import get_global

    if cat.locale.script:
        return cat.locale.script if cat.locale.script in FONT_STACKS else "Latn"
    likely = get_global("likely_subtags").get(cat.locale.language, "")
    script = likely.split("_")[1] if likely.count("_") >= 1 else "Latn"
    if cat.locale.language == "ja":
        return "Jpan"
    return script if script in FONT_STACKS else "Latn"


def _alt(picture: ReportPicture, city: str) -> str:
    return picture.description or picture.credit or city


def _try(cat: Catalogue, key: str, **words: str) -> str:
    """A message, or "" where it needs a value the report does not have
    (legacy's ``format`` failing on, e.g., ``{policy_checklist_hazards}``)."""
    try:
        return cat.t(key, **words)
    except KeyError:
        return ""


def _context_blocks(
    cat: Catalogue, context: ReportContext, words: dict[str, str]
) -> dict[str, str]:
    """The introduction page's context headings and blurbs (:3314-3360)."""
    narrative = context.reporting.languages.get(cat.tag)
    out: dict[str, str] = {}
    for key, field in _CONTEXT:
        element = _CONTEXT_ELEMENT[key]
        given = (getattr(narrative, field) if narrative else None) or ""
        if not given.strip() and context.reporting.publication_ready:
            out[element] = out[f"{element} blurb"] = ""
            continue
        blurb = given if given.strip() else _try(cat, f"{key}_blurb", **words)
        out[f"{element} blurb"] = blurb
        out[element] = cat.t(key, **words) if blurb else ""  # R-04
    return out


def _legend_texts(cat: Catalogue, context: ReportContext) -> dict[str, str]:
    """The study-region map's legend (:2708-2764). With both boundary layers
    the three patches; otherwise the study region's alone, in the first slot."""
    if len(context.boundary_sources) == 2:
        admin, urban = context.boundary_sources
        return {
            "study region legend patch text a": cat.t(
                "study_region_legend_patch_text_a", source=admin
            ),
            "study region legend patch text b": cat.t(
                "study_region_legend_patch_text_b", source=urban
            ),
            "study region legend patch text c": cat.t(
                "study_region_legend_patch_text_c", source=cat.t("intersection")
            ),
        }
    return {
        "study region legend patch text a": cat.t(
            "study_region_legend_patch_text_c",
            source=context.citations.boundaries or context.city_name,
        ),
        "study region legend patch text b": "",
        "study region legend patch text c": "",
    }


def _stat_sentences(
    cat: Catalogue, context: ReportContext, words: dict[str, str]
) -> dict[str, str]:
    """The sentences that print a city-level share (:3416-3482, :2971-3049)."""
    s = context.stats

    def pct(value: float | None) -> str:
        return cat.percent(value or 0.0)

    def threshold(value: float | None) -> str:  # R-09: the results', not a constant
        return "" if value is None else cat.number(value)

    density_units = cat.t("density_units")
    pt_key = (
        "percentage_of_population_with_access_to_public_transport_with_service_frequency_of_20_minutes_or_less"
        if s.public_transport_frequent
        else "percentage_of_population_with_access_to_public_transport"
    )
    return {
        "walkability_above_median_pct": cat.t(
            "walkability_above_median_pct",
            percent=pct(s.walkability_above_median),
            city_name=words["city_name"],
        ),
        "population_caption": cat.t(
            "population_caption", population_name=context.population_name
        ),
        "Mean 1000 m neighbourhood population per km²": cat.t(
            "optimal_range_mean_1000_m_neighbourhood_population_per_km"
            if s.population_density_threshold_published
            else "neighbourhood_population_density_at_least",
            percent=pct(s.population_density_meets),
            n=threshold(s.population_density_threshold),
            per_unit=density_units,
            city_name=words["city_name"],
        ),
        "Mean 1000 m neighbourhood street intersections per km²": cat.t(
            "optimal_range_mean_1000_m_neighbourhood_street_intersections_per_km"
            if s.intersection_density_threshold_published
            else "neighbourhood_intersection_density_at_least",
            percent=pct(s.intersection_density_meets),
            n=threshold(s.intersection_density_threshold),
            per_unit=density_units,
            city_name=words["city_name"],
        ),
        "pct_access_500m_pt_label": cat.t(
            pt_key,
            percent=pct(s.public_transport),
            city_name=words["city_name"],
            distance=_distance(cat, s.public_transport_distances_m),
        )
        .replace("\n", " ")
        .replace("  ", " "),
        "pct_access_500m_public_open_space_large_score_label": cat.t(
            "percentage_of_population_with_access_to_public_open_space_of_area_1_5_hectares_or_larger",
            percent=pct(s.large_open_space),
            city_name=words["city_name"],
            distance=_distance(cat, s.large_open_space_distances_m),
        )
        .replace("\n", " ")
        .replace("  ", " "),
        "overall_greenery_label": cat.t(
            "overall_greenery_label", percent=pct(s.green_cover)
        ),
        "green_space_accessibility_label": cat.t(
            "green_space_accessibility_label",
            percent=pct(s.green_space_access),
            distance=_distance(cat, s.green_space_distances_m),
        ),
        "land_surface_temperature_label": cat.t(
            "land_surface_temperature_label",
            start_date=s.hot_season_start,
            end_date=s.hot_season_end,
        ),
        "global_urban_heat_vulnerability_index_label": cat.t(
            "global_urban_heat_vulnerability_index_label",
            percent=pct(s.heat_most_vulnerable),
        ),
    }


def _citations(cat: Catalogue, context: ReportContext, words: dict[str, str]) -> str:
    """The credits page (:2612-2671 with ghsci.py :3744)."""
    study = "\n\n".join(
        [_SITE, _SPATIAL_CITATION, _THRESHOLDS_CITATION, _SOFTWARE_CITATION]
    )
    c = context.citations
    block = (
        f"{cat.t('citation_series')}: {study}\n\n"
        f"{cat.t('citation_population')}: {c.population}\n\n"
        f"{cat.t('citation_boundaries')}: {c.boundaries}\n\n"
        f"{cat.t('citation_features')}: {c.osm}"
        + (f"\n\n{cat.t('citation_imagery')}: {c.imagery}" if c.imagery else "")
    )
    authors = cat.t("authors", author_names=_author_names(cat, context))
    translators = cat.messages.get("translation_names", "")
    translation = cat.t("translation") if translators else ""
    other = cat.t("example_report_only") if context.reporting.example else ""
    observatory = f"{_OBSERVATORY} {cat.number(context.created_at.year, '0')}"
    end = f"{cat.t('edited', editor_names=_EDITOR_NAMES)}\n\n{translation}\n\n{other}\n\n{observatory}"
    text = f"{block}\n\n{authors}\n\n{end}"
    return text.replace("\n\n\n\n", "\n\n").replace("\n\n\n\n", "\n\n")


def _author_names(cat: Catalogue, context: ReportContext) -> str:
    return ", ".join(context.authors) if context.authors else cat.t("author_names")


def _citation_doi(
    cat: Catalogue,
    context: ReportContext,
    title_line1: str,
    title_city: str,
    title_line2: str,
    ready: bool,
) -> str:
    """The back page's citation (ghsci.py :3771-3782, :3123-3147)."""
    authors = _author_names(cat, context).rstrip(".")  # R-08
    doi = context.reporting.doi or _SERIES_DOI
    city_part = title_city.removesuffix(f" ({cat.t('draft_only_header_warning')})")
    translation = (
        f" {cat.t('translation')}."
        if cat.tag != "en" and cat.messages.get("translation_names")
        else ""
    )
    text = (
        f"{authors}. {cat.number(context.year, '0')}. {title_line1}: {city_part}"
        f"—{title_line2} ({cat.t('language')}).{translation} In {_SERIES_CITATION} {doi}"
    )
    if context.reporting.example:
        text += " (example report)"
    if not ready:
        text += f" ({cat.t('draft_only_header_warning')})."
    return text


def _static_images(cat: Catalogue, context: ReportContext) -> dict[str, dict[str, Any]]:
    """The template's own pictures, keyed by element name or "page:name".
    Decorative ones (alt None) are drawn as PDF artifacts; the others carry
    alternative text in the report's language."""
    images: dict[str, dict[str, Any]] = {
        "cover_image": {
            "src": _ASSETS + "cover-background-sage-base-box.svg",
            "alt": None,
        },
        "cover_logo": {
            "src": _ASSETS + "gohsc-colour-logo-transparent.svg",
            "alt": _OBSERVATORY,
        },
        "25 global cities": {
            "src": _ASSETS + "25-city-global-map.svg",
            "alt": cat.t("25_city_study_header"),
        },
        "8:thresholds image": {
            "src": _ASSETS + "illustrative-density-thresholds-population-no-text.svg",
            "alt": cat.t("neighbourhood_population_density_per_km"),
        },
        "9:thresholds image": {
            "src": _ASSETS
            + "illustrative-density-thresholds-intersections-no-text.svg",
            "alt": cat.t("neighbourhood_intersection_density_per_km"),
        },
        "cc": {"src": _ASSETS + "cc.svg", "alt": None},
        "by": {"src": _ASSETS + "by.svg", "alt": None},
        "nc": {"src": _ASSETS + "nc.svg", "alt": None},
    }
    if len(context.boundary_sources) == 2:
        images |= {
            "study region legend patch a": {
                "src": _ASSETS + "study-region-legend-patches-administrative.svg",
                "alt": None,
            },
            "study region legend patch b": {
                "src": _ASSETS + "study-region-legend-patches-urban.svg",
                "alt": None,
            },
            "study region legend patch c": {
                "src": _ASSETS + "study-region-legend-patches-study-region.svg",
                "alt": None,
            },
        }
    else:
        images["study region legend patch a"] = {
            "src": _ASSETS + "study-region-legend-patches-study-region.svg",
            "alt": None,
        }
    return images


# What the grain's sentence cites: Monaco on the fishnet, one methodology, only
# the cell size changed (METHODOLOGY_DECISIONS.md, "The analysis grain moves the
# answer more than the methodology does": pop_walkability 0.4353 at 100 m,
# 0.1951 at 250 m).
_GRAIN_CHANGE = (55, 100, 250)


def _about(
    report: Catalogue, about: ReportAbout, areas: ReportAreas | None = None
) -> dict[str, Any]:
    """The "About these figures" page: a heading, one labelled line per fact,
    then the data credits, each as its source asks to be credited.

    In the report's language when it has the page's phrases, else wholly in
    English, numbers and day names too, and tagged as English: English phrases
    around another language's numerals and units read in neither."""
    cat = report if report.translates("about_figures") else Catalogue(BASE_LOCALE)
    not_recorded = cat.t("not_recorded")
    methods = [
        cat.t("about_method_digest", label=m.label, digest=m.policy_sha256)
        if m.policy_sha256
        else cat.t("about_method_not_recorded", label=m.label)
        for m in about.methods
    ]
    software = [cat.t("about_software_version", version=v) for v in about.software]
    replication = (
        about.osm_replication.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        if about.osm_replication is not None
        else not_recorded
    )
    feeds = [c.name for c in about.credits if c.role == "gtfs"]
    if not feeds:
        timetables = cat.t("about_timetables_none")
    elif about.timetables is None:
        timetables = "; ".join(feeds)
    else:
        hours = about.timetables
        timetables = cat.t(
            "about_timetables_hours",
            feeds="; ".join(feeds),
            start=hours.start,
            end=hours.end,
            days=_days(cat, hours.days),
        )
    percent, fine, coarse = _GRAIN_CHANGE
    grain = (
        cat.t("about_grain_cells", size=cat.unit(about.grain_m, "length-meter"))
        if about.grain_m is not None
        else cat.t("about_grain_pixels")
    )
    sensitivity = cat.t(
        "about_grain_sensitivity",
        percent=cat.percent(percent, 0),
        fine=cat.unit(fine, "length-meter"),
        coarse=cat.unit(coarse, "length-meter"),
    )
    items = [
        ("about_method", "\n".join(methods) or not_recorded),
        ("about_software", "\n".join(software) or not_recorded),
        ("about_osm", replication),
        ("about_timetables", timetables),
        ("about_population", about.population or not_recorded),
    ]
    if about.retrieved:
        days = "; ".join(f"{d}: {', '.join(t)}" for d, t in about.retrieved.items())
        items.append(("about_retrieved", days))
    items.append(("about_grain", f"{grain}. {sensitivity}"))
    if areas is not None:
        items.append(("about_areas", _areas_note(cat, areas, not_recorded)))
    if about.imagery is not None:
        items.append(("about_imagery", _imagery(cat, about.imagery, not_recorded)))
    return {
        "lang": cat.locale.language,
        "dir": cat.direction,
        "title": cat.t("about_figures"),
        "items": [{"label": cat.t(key), "body": body} for key, body in items],
        "credits_title": cat.t("about_credits"),
        "credits": [_credit(cat, credit) for credit in about.credits],
    }


def _areas_note(cat: Catalogue, areas: ReportAreas, not_recorded: str) -> str:
    """Whether the areas' residents add up to the city's, and if not, why; only
    their count while either total is unknown. Then what a hatched area
    means: the maps by areas hatch an area with no value."""

    def people(residents: float | None) -> str:
        return not_recorded if residents is None else cat.number(residents)

    count = areas.count  # a number: the message picks its plural form
    if areas.adds_up:
        total = cat.t("about_areas_add_up", count=count)
    elif areas.shortfall is None:
        total = cat.t("about_areas_count", count=count)
    else:
        total = cat.t(
            f"about_areas_{areas.shortfall}",
            count=count,
            areas=people(areas.areas_population),
            city=people(areas.region_population),
        )
    return f"{total} {cat.t('about_areas_no_value')}"


def _imagery(cat: Catalogue, imagery: ReportImagery, not_recorded: str) -> str:
    """The inputs of the green space and urban heat pages, a line each."""
    lines = []
    if imagery.green_scenes is not None:
        lines.append(
            cat.t(
                "about_imagery_green",
                year=str(imagery.green_year),
                scenes=cat.number(imagery.green_scenes),
            )
        )
    if imagery.hot_season is not None:
        lines.append(
            cat.t(
                "about_imagery_heat",
                start=imagery.hot_season[0],
                end=imagery.hot_season[1],
                landsat=cat.number(imagery.landsat_scenes or 0),
                sentinel2=cat.number(imagery.sentinel2_scenes or 0),
            )
        )
        lines.append(
            cat.t(
                "about_imagery_inputs",
                zones=imagery.climate_zones or not_recorded,
                ages=imagery.age_structure or not_recorded,
                deprivation=imagery.deprivation or not_recorded,
            )
        )
    return "\n".join(lines)


def _days(cat: Catalogue, days: Sequence[int]) -> str:
    """Days of the week in the report's language: a run of three or more as its
    first and last ("Monday–Friday"), otherwise each one."""
    names = [cat.locale.days["format"]["wide"][day] for day in days]
    if len(days) >= 3 and list(days) == list(range(days[0], days[-1] + 1)):
        return f"{names[0]}–{names[-1]}"
    return ", ".join(names)


def _credit(cat: Catalogue, credit: Credit) -> str:
    """One credit: the source, its credit line and licence, the notice its
    licence asks for, and where to read it. References, so never translated;
    only the licence's label is."""
    licence = (
        cat.t("about_licence", licence=credit.licence)
        if credit.licence_stated
        else cat.t("licence_not_stated")
    )
    if credit.licence_url and credit.licence_url != credit.licence:
        licence += f" ({credit.licence_url})"
    source = (
        credit.name
        if credit.attribution == credit.name
        else f"{credit.name}: {credit.attribution}"
    )
    parts = [source.rstrip("."), licence]
    if credit.notice:
        parts.append(credit.notice.rstrip("."))
    if credit.doi:
        parts.append(f"https://doi.org/{credit.doi}")
    elif credit.url:
        parts.append(credit.url)
    return ". ".join(parts)


__all__ = ["FONT_STACKS", "TEMPLATE", "build_view"]
