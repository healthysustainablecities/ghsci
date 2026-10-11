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
from ghsci.api.errors import PayloadTooLargeError, ProblemError, problem_error_handler
from ghsci.i18n import BASE_LOCALE
from ghsci.i18n.languages import ui_languages
from ghsci.indicators._metric_labels import BASIS_NOTES
from ghsci.settings.deployment import DeploymentConfig, I18nSettings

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
