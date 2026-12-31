"""The words the API sends a reader, in the reader's language.

English lives with the code that owns it: indicator copy in
``ghsci.indicators._metric_labels``, layer names in ``layer_registry``, error
details on the error classes. Another language translates them by key in
``src/ghsci/i18n/app/<tag>.json`` (inlang message format, like the web app's
messages); a key missing there reads in English, so English never needs a
catalogue of its own. :func:`english` lists every key that can be translated.

Each request is served in :func:`request_locale`: an explicit ``?lang``, then the
signed-in user's saved language, then ``Accept-Language``, then English, always
among the languages this deployment offers. The web app sends its own language in
``Accept-Language`` on every request, and that is the saved one once signed in, so
a response varies on that header alone.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from functools import cache
from importlib import resources
from typing import TYPE_CHECKING, Annotated, Any

from babel import Locale
from babel.numbers import format_decimal
from fastapi import Depends, Query, Request

from ghsci.i18n import BASE_LOCALE, fallback_chain
from ghsci.i18n.languages import UiLanguage, negotiate, offered

if TYPE_CHECKING:
    from ghsci.api.metric_models import PublishedGrain, PublishedMetric
    from ghsci.indicators import metrics

_PLACEHOLDER = re.compile(r"\{(\w+)\}")

# What the two answers of a yes/no map are called, where "Yes" and "No" would not
# say enough. Here and not in the indicator's copy: see ``api.metric_models``.
_YES_NO_WORDS = {
    "pct_urban_heat_guhvi_class_5_most_vulnerable": (
        "Most vulnerable",
        "Other areas",
    ),
}


def deployment_languages(deployment: Any | None) -> list[UiLanguage]:
    """The languages this deployment offers: the stable and beta ones, plus the
    preview ones it lists (``i18n.preview_languages``)."""
    return offered(deployment.i18n.preview_languages if deployment is not None else [])


@cache
def _cldr(locale: str) -> Locale:
    """The CLDR data of ``locale`` (a BCP 47 tag)."""
    return Locale.parse(locale, sep="-")


def request_locale(request: Request, lang: str | None = None) -> str:
    """The offered language this request is served in (see the module doc).
    Never raises: error handlers call it too."""
    app = request.scope.get("app")
    deployment = getattr(app.state, "deployment", None) if app is not None else None
    tags = [language.tag for language in deployment_languages(deployment)]
    # Stashed by the route's session dependency, which runs before this one
    # (``auth_dependencies.request_identity``, whose module imports this one's).
    identity = getattr(request.state, "identity", None)
    saved = identity.user.ui_language if identity is not None else None
    for choice in (lang, saved, request.headers.get("accept-language")):
        match = negotiate(choice, tags)
        if match is not None:
            return match
    return BASE_LOCALE


async def _locale(
    request: Request,
    lang: Annotated[
        str | None,
        Query(
            description="Answer in this language (BCP 47) instead of the user's "
            "saved one or Accept-Language."
        ),
    ] = None,
) -> str:
    return request_locale(request, lang)


LocaleDep = Annotated[str, Depends(_locale)]


@cache
def _translations(tag: str) -> dict[str, str]:
    path = resources.files("ghsci.i18n").joinpath("app", f"{tag}.json")
    if not path.is_file():
        return {}
    messages: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    messages.pop("$schema", None)
    return messages


_chain = cache(fallback_chain)


def translate(
    locale: str, key: str, english: str, params: Mapping[str, Any] | None = None
) -> str:
    """``key`` in ``locale``, or ``english`` when no language on its CLDR chain
    has it; ``{placeholders}`` filled from ``params``. An unknown placeholder
    stays as written: this also runs inside error handlers, which must not fail."""
    text = english
    for tag in _chain(locale):
        found = _translations(tag).get(key)
        if found is not None:
            text = found
            break
    values = params or {}
    return _PLACEHOLDER.sub(lambda m: str(values.get(m[1], m[0])), text)


def number(locale: str, value: float) -> str:
    """``value`` as ``locale`` writes numbers (CLDR): 1,234.5 in English,
    1234,5 and 12.345,5 in Spanish."""
    return str(format_decimal(value, locale=_cldr(locale)))


@cache
def english() -> dict[str, str]:
    """Every key a catalogue may translate, with its English text."""
    from ghsci.api.auth_errors import (
        AmbiguousCredentialsProblem,
        AuthRequiredProblem,
        InsufficientScopeProblem,
        InvalidAccessTokenProblem,
        PasswordRequiredProblem,
        RateLimitedProblem,
        TokenLimitProblem,
        TokenNotAcceptedProblem,
        TokenNotFoundProblem,
    )
    from ghsci.api.errors import (
        GeocoderUnavailableError,
        GtfsBusy,
        GtfsCatalogueUnavailable,
        GtfsCheckedOnAdd,
        GtfsDaysInvalid,
        GtfsFeedUnreadable,
        GtfsLinkKeyUnkept,
        GtfsLinkRefused,
        GtfsNoStudyArea,
        PayloadTooLargeError,
        ProjectionRefusedError,
        RegionResolutionError,
        SnapshotInputsMissingError,
        SnapshotNotReadyError,
        SnapshotUnusableError,
        UploadContentRejectedError,
        UploadQuotaExceededError,
        UploadStorageFullError,
    )
    from ghsci.api.region_service import GRID_CELL_WARNING
    from ghsci.indicators._metric_labels import (
        BASIS_NOTES,
        GRAIN_LABELS,
        Group,
        Topic,
    )
    from ghsci.indicators.builtins.destinations import (
        DESTINATIONS,
        destination_names,
    )
    from ghsci.indicators.metrics import metric_publications
    from ghsci.loaders.builtins.poi import builtin_category_labels
    from ghsci.spatial.layer_registry import LAYER_REGISTRY

    words: dict[str, str] = {}
    for key, copy in metric_publications().items():
        words[f"metric.{key}.label"] = copy.label
        if copy.short_label:
            words[f"metric.{key}.short_label"] = copy.short_label
        words[f"metric.{key}.summary"] = copy.summary
        words[f"metric.{key}.unit_label"] = copy.unit_label
        if copy.grid_unit_label:
            words[f"metric.{key}.grid_unit_label"] = copy.grid_unit_label
    for key, (yes, no) in _YES_NO_WORDS.items():
        words[f"metric.{key}.binary_yes"] = yes
        words[f"metric.{key}.binary_no"] = no
    for key in (*(d.key for d in DESTINATIONS), "pt_any", "daily_needs"):
        noun, indefinite = destination_names(key)
        words[f"destination.{key}.noun"] = noun
        words[f"destination.{key}.indefinite"] = indefinite
    words.update({f"topic.{topic.value}": topic.label for topic in Topic})
    words.update({f"group.{group.value}": group.label for group in Group})
    words.update({f"grain.{key}": label for key, label in GRAIN_LABELS.items()})
    words.update({f"basis.{key}": note for key, note in BASIS_NOTES.items()})
    for layer_id, style in LAYER_REGISTRY.items():
        words[f"layer.{layer_id}"] = style.name
        if style.unit_label is not None:
            words[f"layer.{layer_id}.unit_label"] = style.unit_label
    words.update(
        {f"poi_category.{i}": label for i, label in builtin_category_labels().items()}
    )
    # The errors a reader is shown in their language; the rest stay English.
    for error in (
        AuthRequiredProblem,
        InvalidAccessTokenProblem,
        RateLimitedProblem,
        AmbiguousCredentialsProblem,
        TokenNotAcceptedProblem,
        InsufficientScopeProblem,
        PasswordRequiredProblem,
        TokenLimitProblem,
        TokenNotFoundProblem,
        PayloadTooLargeError,
        GtfsNoStudyArea,
        GtfsCatalogueUnavailable,
        GtfsFeedUnreadable,
        GtfsBusy,
        GtfsLinkRefused,
        GtfsLinkKeyUnkept,
        GtfsCheckedOnAdd,
        GtfsDaysInvalid,
        RegionResolutionError,
        ProjectionRefusedError,
        GeocoderUnavailableError,
        SnapshotInputsMissingError,
        SnapshotNotReadyError,
        SnapshotUnusableError,
        UploadContentRejectedError,
        UploadQuotaExceededError,
        UploadStorageFullError,
    ):
        words[f"error.{error.problem_code}.title"] = error.problem_title
        if error.problem_detail is not None:
            words[error.detail_key()] = error.problem_detail
    words["region.grid_cell_warning"] = GRID_CELL_WARNING
    return words


def localized_metrics(
    items: list[metrics.PublishedMetric], locale: str
) -> list[PublishedMetric]:
    """The portal metric catalogue in ``locale``, in the order given, with its
    yes/no grains and those whose squares can share a value marked."""
    from ghsci.api.metric_distribution import yes_no_slugs
    from ghsci.api.metric_models import PublishedGrain, PublishedMetric
    from ghsci.indicators._metric_labels import BASIS_NOTES
    from ghsci.indicators.metrics import metric_publications

    publications = metric_publications()
    basis_of = {note: kind for kind, note in BASIS_NOTES.items()}

    def say(key: str, english_text: str) -> str:
        return translate(locale, key, english_text)

    def grain(metric: str, g: metrics.PublishedGrain) -> PublishedGrain:
        unit = "unit_label"
        if g.grain == "grid_cell" and publications[metric].grid_unit_label:
            unit = "grid_unit_label"
        binary = g.slug in yes_no_slugs()
        yes = no = None
        if binary and metric in _YES_NO_WORDS:
            yes, no = (
                say(f"metric.{metric}.{key}", word)
                for key, word in zip(
                    ("binary_yes", "binary_no"), _YES_NO_WORDS[metric], strict=True
                )
            )
        words = {
            "label": say(f"grain.{g.grain}", g.label),
            "unit_label": say(f"metric.{metric}.{unit}", g.unit_label),
            "basis_note": say(f"basis.{basis_of[g.basis_note]}", g.basis_note),
            "shared_squares": basis_of[g.basis_note] == "per_km_square",
            "binary": binary,
            "binary_yes": yes,
            "binary_no": no,
        }
        return PublishedGrain.model_validate(dict(g) | words)

    def metric(m: metrics.PublishedMetric) -> PublishedMetric:
        label = say(f"metric.{m.key}.label", m.label)
        named_short = publications[m.key].short_label is not None
        words = {
            "label": label,
            "short_label": say(f"metric.{m.key}.short_label", m.short_label)
            if named_short
            else label,
            "summary": say(f"metric.{m.key}.summary", m.summary),
            "unit_label": say(f"metric.{m.key}.unit_label", m.unit_label),
            "topic_label": say(f"topic.{m.topic}", m.topic_label),
            "group_label": say(f"group.{m.group}", m.group_label)
            if m.group_label
            else None,
            "grains": [grain(m.key, g) for g in m.grains],
        }
        return PublishedMetric.model_validate(dict(m) | words)

    return [metric(m) for m in items]


def localized_poi_category(category_id: str, label: str, locale: str) -> str:
    """The label of a packaged POI category in ``locale``. An operator's category keeps
    its own, also when it replaces a packaged one under the same id."""
    from ghsci.loaders.builtins.poi import builtin_category_labels

    if locale == BASE_LOCALE or builtin_category_labels().get(category_id) != label:
        return label
    return translate(locale, f"poi_category.{category_id}", label)


def localized_layer_names(
    layers: list[dict[str, Any]], locale: str
) -> list[dict[str, Any]]:
    """Manifest layer entries with their ``name`` and ``unit_label``, and the labels of
    the packaged POI categories, in ``locale``."""
    if locale == BASE_LOCALE:
        return layers

    def category(entry: dict[str, Any]) -> dict[str, Any]:
        label = localized_poi_category(entry["id"], entry["label"], locale)
        return {**entry, "label": label}

    return [
        {
            **layer,
            "name": translate(locale, f"layer.{layer['id']}", layer["name"]),
            **(
                {
                    "unit_label": translate(
                        locale, f"layer.{layer['id']}.unit_label", layer["unit_label"]
                    )
                }
                if layer.get("unit_label")
                else {}
            ),
            **(
                {"categories": [category(c) for c in layer["categories"]]}
                if layer.get("categories")
                else {}
            ),
        }
        for layer in layers
    ]


def localized_topics(locale: str) -> list[dict[str, str]]:
    """``/catalog/enums`` topics, ``{key, label}`` in display order and in ``locale``:
    the one source of a topic's heading for every view that groups indicators."""
    from ghsci.indicators._metric_labels import Topic

    return [
        {
            "key": topic.value,
            "label": translate(locale, f"topic.{topic.value}", topic.label),
        }
        for topic in Topic
    ]


def localized_countries(
    countries: list[dict[str, Any]], locale: str
) -> list[dict[str, Any]]:
    """``/catalog/enums`` countries named and sorted for ``locale``, from CLDR."""
    if locale == BASE_LOCALE:
        return countries
    names = _cldr(locale).territories
    named = [{**c, "name": names.get(c["code"], c["name"])} for c in countries]
    return sorted(named, key=lambda c: _collation_key(c["name"]))


def _collation_key(text: str) -> tuple[str, str]:
    """Letters first, then accents and case, as CLDR's root collation orders
    Latin text: "Åland" sorts with "Aland", not after "Zimbabwe".

    ponytail: no per-language tailoring (Spanish puts ñ after n; here it sorts
    with n) and other scripts sort by code point. ICU (PyICU) replaces this when
    a language needs its own order."""
    letters = "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    )
    return letters.casefold(), text


__all__ = [
    "LocaleDep",
    "english",
    "localized_countries",
    "localized_topics",
    "localized_layer_names",
    "localized_metrics",
    "number",
    "request_locale",
    "translate",
]
