"""Tier 2 — the app's languages: the registry, the deployment's preview list,
and how an ``Accept-Language`` header picks one."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.i18n import BASE_LOCALE, SHIPPED
from ghsci.i18n.languages import negotiate, offered, ui_languages
from ghsci.settings.deployment import I18nSettings

pytestmark = pytest.mark.unit


def test_the_registry_is_coherent() -> None:
    languages = ui_languages()
    tags = [lang.tag for lang in languages]
    assert tags[0] == BASE_LOCALE
    assert languages[0].status == "stable"
    assert len(set(tags)) == len(tags)
    # A user's language is always one the report can follow.
    assert set(tags) <= set(SHIPPED)
    assert {lang.status for lang in languages} <= {"stable", "beta", "preview"}


def test_preview_languages_are_offered_only_where_listed() -> None:
    previews = [lang.tag for lang in ui_languages() if lang.status == "preview"]
    assert previews, "the pilot language is a preview until reviewed"
    assert [lang.tag for lang in offered()] == [
        lang.tag for lang in ui_languages() if lang.status != "preview"
    ]
    assert {lang.tag for lang in offered(previews)} == {
        lang.tag for lang in ui_languages()
    }


def test_languages_name_themselves() -> None:
    names = {lang.tag: (lang.name, lang.direction) for lang in ui_languages()}
    assert names["en"] == ("English", "ltr")
    assert names["es"] == ("español", "ltr")


def test_the_deployment_may_list_only_preview_languages() -> None:
    assert I18nSettings(preview_languages=["es"]).preview_languages == ["es"]
    with pytest.raises(ValidationError, match="not preview languages"):
        I18nSettings(preview_languages=["en"])
    with pytest.raises(ValidationError, match="not preview languages"):
        I18nSettings(preview_languages=["xx"])


OFFERED = ["en", "es", "es-419", "zh-Hant", "zh", "pt"]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        # Likely script first: Taiwan and Hong Kong read Traditional Chinese.
        ("zh-TW", "zh-Hant"),
        ("zh-HK, en;q=0.5", "zh-Hant"),
        ("zh-CN", "zh"),
        # CLDR parents: Mexican Spanish is Latin American before it is Spanish.
        ("es-MX", "es-419"),
        ("es-ES", "es"),
        ("pt-BR", "pt"),
        ("en-GB", "en"),
        ("EN-us", "en"),
        # Preference order is q, then header order; English is not a fallback
        # for someone who asked for French and Spanish.
        ("fr, es;q=0.8", "es"),
        ("es;q=0.5, zh-TW;q=0.9", "zh-Hant"),
        ("de;q=0, es", "es"),
        ("es;q=abc, en", "en"),
        # Nothing usable.
        ("fr", None),
        ("*", None),
        ("", None),
        (None, None),
        ("x-klingon, ;q=1", None),
    ],
)
def test_negotiation(header: str | None, expected: str | None) -> None:
    assert negotiate(header, OFFERED) == expected


def test_a_traditional_script_never_falls_back_to_simplified() -> None:
    assert negotiate("zh-TW", ["en", "zh"]) is None
