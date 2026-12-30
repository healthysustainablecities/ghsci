"""Tier 2 — the API's vocabulary in other languages: the catalogues under
``src/ghsci/i18n/app`` are sound, a request picks its language, and a missing
translation reads in English."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

import ghsci.i18n
from ghsci.api import vocabulary
from ghsci.api.errors import (
    PayloadTooLargeError,
    ProblemError,
    UploadContentRejectedError,
    problem_error_handler,
)
from ghsci.api.region_service import grid_cell_warning
from ghsci.i18n import BASE_LOCALE
from ghsci.i18n.languages import ui_languages
from ghsci.indicators._metric_labels import BASIS_NOTES
from ghsci.indicators.metrics import published_metrics
from ghsci.settings.deployment import DeploymentConfig, I18nSettings
from ghsci.spatial.layer_registry import LAYER_REGISTRY

pytestmark = pytest.mark.unit

APP_CATALOGUES = Path(ghsci.i18n.__file__).parent / "app"
RANK = {"preview": 0, "beta": 1, "stable": 2}


def _load(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    messages: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    messages.pop("$schema", None)
    return messages


def _placeholders(text: str) -> list[str]:
    return sorted(re.findall(r"\{(\w+)\}", text))


def _translating(monkeypatch: pytest.MonkeyPatch, **by_tag: dict[str, str]) -> None:
    monkeypatch.setattr(vocabulary, "_translations", lambda tag: by_tag.get(tag, {}))


def test_catalogues_translate_known_keys_and_keep_their_placeholders() -> None:
    english = vocabulary.english()
    tags = {language.tag for language in ui_languages()}
    files = [p for p in APP_CATALOGUES.glob("*.json") if ".review." not in p.name]
    assert files, "the pilot language has its catalogue"
    for path in files:
        tag = path.stem
        assert tag in tags and tag != BASE_LOCALE, f"{path.name}: not an app language"
        messages = _load(path)
        for key, text in messages.items():
            assert key in english, f"{tag}: {key!r} is not a key the API translates"
            assert _placeholders(text) == _placeholders(english[key]), (tag, key)
        for key, state in _load(APP_CATALOGUES / f"{tag}.review.json").items():
            assert key in messages, f"{tag}.review.json: {key!r} has no translation"
            assert state in {"approved", "draft"}, (tag, key, state)


def test_a_language_claims_no_more_than_its_server_reviews_support() -> None:
    # The web app's messages pass the same gate in svelte/scripts/i18n.mjs.
    english = vocabulary.english()
    for language in ui_languages():
        if language.tag == BASE_LOCALE:
            continue
        messages = _load(APP_CATALOGUES / f"{language.tag}.json")
        review = _load(APP_CATALOGUES / f"{language.tag}.review.json")
        approved = sum(
            key in messages and review.get(key) == "approved" for key in english
        )
        share = approved / len(english)
        qualifies = "stable" if share == 1 else "beta" if share >= 0.8 else "preview"
        assert RANK[language.status] <= RANK[qualifies], (
            f"{language.tag} is declared {language.status}; "
            f"its server reviews support {qualifies}"
        )


def test_every_basis_note_names_one_basis() -> None:
    # localized_metrics finds a grain's basis from its English note.
    assert len(set(BASIS_NOTES.values())) == len(BASIS_NOTES)


def test_a_missing_translation_reads_in_english_along_the_cldr_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _translating(monkeypatch, es={"layer.region": "Región"})
    # es-MX reaches es through es-419.
    assert vocabulary.translate("es-MX", "layer.region", "Region") == "Región"
    assert vocabulary.translate("es", "layer.network", "Street network") == (
        "Street network"
    )
    assert vocabulary.translate("en", "layer.region", "Region") == "Region"


def test_placeholders_are_filled_and_an_unknown_one_stays_as_written() -> None:
    text = "over {max_bytes} bytes {unknown}"
    assert vocabulary.translate("en", "k", text, {"max_bytes": 5}) == (
        "over 5 bytes {unknown}"
    )


def _request(
    *, accept: str | None = None, saved: str | None = None, previews: tuple[str, ...]
) -> Request:
    deployment = DeploymentConfig(i18n=I18nSettings(preview_languages=list(previews)))
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(b"accept-language", accept.encode())] if accept else [],
            "query_string": b"",
            "app": SimpleNamespace(state=SimpleNamespace(deployment=deployment)),
        }
    )
    if saved is not None:
        request.state.identity = SimpleNamespace(
            user=SimpleNamespace(ui_language=saved)
        )
    return request


@pytest.mark.parametrize(
    ("lang", "saved", "accept", "expected"),
    [
        ("es", "en", "en", "es"),  # an explicit ?lang first,
        (None, "es", "en", "es"),  # then the user's saved language,
        (None, None, "es-MX, en;q=0.5", "es"),  # then the browser's,
        (None, None, None, "en"),  # then English.
        ("xx", "es", None, "es"),  # A language nobody offers is skipped.
    ],
)
def test_the_request_language(
    lang: str | None, saved: str | None, accept: str | None, expected: str
) -> None:
    request = _request(accept=accept, saved=saved, previews=("es",))
    assert vocabulary.request_locale(request, lang) == expected


def test_a_preview_language_serves_only_where_the_deployment_offers_it() -> None:
    request = _request(accept="es", saved="es", previews=())
    assert vocabulary.request_locale(request, "es") == "en"


def test_an_error_detail_is_translated_with_its_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _translating(
        monkeypatch,
        es={
            "error.payload_too_large.detail": "el archivo supera los {max_bytes} bytes"
        },
    )
    app = FastAPI()
    app.state.deployment = DeploymentConfig(i18n=I18nSettings(preview_languages=["es"]))
    app.add_exception_handler(ProblemError, problem_error_handler)

    @app.get("/upload")
    def upload() -> None:
        raise PayloadTooLargeError(1024)

    client = TestClient(app)
    english = client.get("/upload")
    spanish = client.get("/upload", headers={"Accept-Language": "es"})

    body: dict[str, Any] = english.json()
    assert body["detail"] == "upload exceeds the 1024-byte limit for this file type"
    assert body["context"] == {"max_bytes": 1024}
    assert "content-language" not in english.headers
    translated: dict[str, Any] = spanish.json()
    assert translated["detail"] == "el archivo supera los 1024 bytes"
    # Only the detail changed: code, context and the untranslated title did not.
    assert translated | {"detail": body["detail"]} == body
    assert spanish.headers["content-language"] == "es"


def test_a_detail_variant_has_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two refusals share the upload_rejected code; the content one is a variant.
    _translating(
        monkeypatch,
        es={"error.upload_rejected.content": "no es {kind} (dice {ext})"},
    )
    app = FastAPI()
    app.state.deployment = DeploymentConfig(i18n=I18nSettings(preview_languages=["es"]))
    app.add_exception_handler(ProblemError, problem_error_handler)

    @app.get("/upload")
    def upload() -> None:
        raise UploadContentRejectedError("osm_pbf", ".pbf")

    spanish: dict[str, Any] = TestClient(app).get("/upload?lang=es").json()
    assert spanish["code"] == "upload_rejected"
    assert spanish["detail"] == "no es osm_pbf (dice .pbf)"


def test_the_grid_warning_writes_numbers_the_reader_s_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _translating(
        monkeypatch, es={"region.grid_cell_warning": "{size} m: {cells} > {limit}"}
    )
    assert grid_cell_warning(100, None) is None  # under the ceiling, no warning
    assert grid_cell_warning(1_234_567, 12.5) == (
        "At 12.5 m, this region would have about 1,234,567 cells. The limit is "
        "500,000, so the run would be refused. Choose larger cells or a smaller region."
    )
    assert grid_cell_warning(1_234_567, 12.5, "es") == "12,5 m: 1.234.567 > 500.000"


def test_packaged_poi_categories_follow_the_reader_an_operator_s_keep_theirs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _translating(monkeypatch, es={"poi_category.restaurant": "Restaurante"})
    layers = [
        {
            "id": "poi",
            "type_slug": "poi",
            "name": "Points of interest",
            "categories": [
                {"id": "restaurant", "label": "Restaurant"},
                # an operator overlay replacing a packaged id with its own label
                {"id": "pub", "label": "Taverna"},
                {"id": "kiosk", "label": "Kiosk"},
            ],
        }
    ]

    [poi] = vocabulary.localized_layer_names(layers, "es")

    assert [c["label"] for c in poi["categories"]] == [
        "Restaurante",
        "Taverna",
        "Kiosk",
    ]
    assert "poi_category.restaurant" in vocabulary.english()
    assert vocabulary.localized_layer_names(layers, BASE_LOCALE) is layers


def test_vocabulary_covers_every_layer_id() -> None:
    keys = {f"layer.{layer_id}" for layer_id in LAYER_REGISTRY} | {
        f"layer.{layer_id}.unit_label"
        for layer_id, style in LAYER_REGISTRY.items()
        if style.unit_label is not None
    }
    for words in (vocabulary.english(), _load(APP_CATALOGUES / "es.json")):
        assert {key for key in words if key.startswith("layer.")} == keys


def test_a_layer_s_name_and_unit_follow_the_reader() -> None:
    ids = ("heat_lst", "heat_albedo", "heat_pop_density", "ndvi_year")
    layers = [
        {
            "id": layer_id,
            "type_slug": LAYER_REGISTRY[layer_id].feature_type,
            "name": LAYER_REGISTRY[layer_id].name,
            "unit_label": LAYER_REGISTRY[layer_id].unit_label,
        }
        for layer_id in ids
    ]

    spanish = vocabulary.localized_layer_names(layers, "es")

    # The first two share a feature type; the last has no unit.
    assert [(layer["name"], layer["unit_label"]) for layer in spanish] == [
        ("Temperatura de la superficie", "°C"),
        ("Reflectividad de la superficie", "albedo (0 a 1)"),
        ("Densidad de población en torno a cada cuadrado", "personas por km²"),
        ("NDVI, anual", None),
    ]


@pytest.mark.parametrize("tag", [BASE_LOCALE, "es"])
def test_every_access_destination_is_named_in_every_language(tag: str) -> None:
    """The access view names its destination: every key it accepts (the routed
    destinations and ``pt_any``) has both forms in English and in each catalogue."""
    from ghsci.indicators.builtins.destinations import ROUTED

    words = (
        vocabulary.english() if tag == BASE_LOCALE else vocabulary._translations(tag)  # noqa: SLF001
    )
    for key in (*(d.key for d in ROUTED), "pt_any"):
        for form in ("noun", "indefinite"):
            assert words.get(f"destination.{key}.{form}"), (tag, key, form)


@pytest.mark.parametrize(
    ("locale", "words"),
    [
        (BASE_LOCALE, ("Most vulnerable", "Other areas")),
        ("es", ("Más vulnerables", "Otras zonas")),
    ],
)
def test_a_yes_no_grid_grain_is_marked_and_may_name_its_two_answers(
    locale: str, words: tuple[str, str]
) -> None:
    served = {
        (m.key, g.grain): (g.binary, g.binary_yes, g.binary_no)
        for m in vocabulary.localized_metrics(published_metrics(), locale)
        for g in m.grains
    }
    heat = "pct_urban_heat_guhvi_class_5_most_vulnerable"
    assert served[heat, "grid_cell"] == (True, *words)
    assert served[heat, "region"] == (False, None, None)
    # No words of its own: the client says Yes and No.
    threshold = "local_nh_population_density_meets_threshold"
    assert served[threshold, "grid_cell"] == (True, None, None)


def test_only_the_heat_maps_share_values_between_squares() -> None:
    from ghsci.indicators.metrics import published_metrics

    shared = {
        g.slug
        for m in vocabulary.localized_metrics(published_metrics(), "es")
        for g in m.grains
        if g.shared_squares
    }
    assert "urban_heat_guhvi" in shared
    assert "pct_urban_heat_guhvi_class_5_most_vulnerable" in shared
    assert all("urban_heat" in slug and not slug.startswith("pop_") for slug in shared)


def test_the_catalogue_keeps_its_order_in_every_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ghsci.indicators.metrics import published_metrics

    english = published_metrics()
    spanish = vocabulary.localized_metrics(english, "es")
    assert [m.key for m in spanish] == [m.key for m in english]
    assert (spanish[0].short_label, spanish[0].group_label) == (
        "Mercado de alimentos",
        "Tiendas de alimentación",
    )
    _translating(monkeypatch, es={})
    untranslated = vocabulary.localized_metrics(english, "es")[0]
    assert (untranslated.short_label, untranslated.group_label) == (
        "Food market",
        "Food shops",
    )
