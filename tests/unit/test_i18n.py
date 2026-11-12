"""Tier 2 — the report message catalogue (``ghsci.i18n``)."""

from __future__ import annotations

import io
import json
import re
import shutil
from pathlib import Path

import pytest

import ghsci.i18n.__main__ as cli
from ghsci.i18n import SHIPPED, Catalogue, fallback_chain

pytestmark = pytest.mark.unit

_PLACEHOLDER = re.compile(r"\{(\w+)\}")
# Legacy defects in phrases only the Earth Engine templates print: the
# translation drops or renames the placeholder. Kept verbatim from legacy.
_LEGACY_PLACEHOLDER_DEFECTS = {"land_surface_temperature"}


@pytest.mark.parametrize(
    ("tag", "chain"),
    [
        ("es-MX", ["es-MX", "es-419", "es", "en"]),
        ("pt-AO", ["pt-AO", "pt-PT", "pt", "en"]),
        ("zh-Hant-HK", ["zh-Hant-HK", "zh-Hant", "en"]),
        ("zh-Hans-CN", ["zh-Hans-CN", "zh-Hans", "zh", "en"]),
        ("fa", ["fa", "en"]),
        ("en", ["en"]),
    ],
)
def test_fallback_follows_cldr_parents(tag: str, chain: list[str]) -> None:
    assert fallback_chain(tag) == chain


def test_number_strings_match_legacy() -> None:
    """Legacy formats with babel 2.18.0 (``_utils.py:797-799``, ``:3466-3471``)."""
    en, es, ca = Catalogue("en"), Catalogue("es"), Catalogue("ca")
    assert (en.percent(99.2), es.percent(99.2), ca.percent(99.2)) == (
        "99.2%",
        "99,2\xa0%",
        "99,2 %",
    )
    assert en.percent(99.25) == "99.2%"  # legacy's round() first, half-even
    assert (en.number(5700), es.number(5700)) == ("5,700", "5.700")
    assert en.unit(3, "kilometer") == "3 km"
    assert en.unit(1.5, "area-hectare", "long") == "1.5 hectares"


def test_persian_uses_its_own_digits_and_direction() -> None:
    fa = Catalogue("fa")
    assert fa.direction == "rtl"
    assert fa.percent(67.4) == "۶۷٫۴٪"
    assert fa.number(379235) == "۳۷۹٬۲۳۵"


def test_a_unit_without_the_requested_length_uses_another() -> None:
    assert Catalogue("zh").unit(1.5, "area-hectare", "long") == "1.5公顷"


def test_placeholders_fill_from_args_then_from_other_messages() -> None:
    cat = Catalogue("en")
    cat.messages = {"greeting": "{who} by {author_names}", "author_names": "A. Author"}
    assert cat.t("greeting", who="Report", n=3) == "Report by A. Author"
    with pytest.raises(KeyError):
        cat.t("missing")


def test_plural_variants_use_cldr_categories() -> None:
    variant = [
        {
            "declarations": ["input count", "local countPlural = count: plural"],
            "selectors": ["countPlural"],
            "match": {
                "countPlural=one": "{count} map",
                "countPlural=two": "{count} maps (two)",
                "countPlural=other": "{count} maps",
            },
        }
    ]
    en, ar = Catalogue("en"), Catalogue("ar")
    en.messages = ar.messages = {"maps": variant}
    assert [en.t("maps", count=n) for n in (1, 2, 5)] == ["1 map", "2 maps", "5 maps"]
    assert (
        ar.t("maps", count=2) == "2 maps (two)"
    )  # CLDR: ar's default digits are Latin


@pytest.mark.parametrize("tag", SHIPPED)
def test_shipped_languages_have_every_key_and_placeholder(tag: str) -> None:
    english, other = Catalogue("en").messages, Catalogue(tag).messages
    assert set(other) == set(english)
    differ = {
        key
        for key, text in english.items()
        if set(_PLACEHOLDER.findall(json.dumps(text)))
        != set(_PLACEHOLDER.findall(json.dumps(other[key])))
    }
    assert differ <= _LEGACY_PLACEHOLDER_DEFECTS, sorted(differ)


def test_csv_round_trip_is_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for tag in ("en", "fa"):
        shutil.copy(cli.MESSAGES / f"{tag}.json", tmp_path / f"{tag}.json")
    monkeypatch.setattr(cli, "MESSAGES", tmp_path)
    out = io.StringIO()
    cli.export("fa", out)
    (tmp_path / "fa.csv").write_text(out.getvalue(), encoding="utf-8")
    original = (tmp_path / "fa.json").read_bytes()
    assert cli.import_("fa", tmp_path / "fa.csv") == 0
    assert (tmp_path / "fa.json").read_bytes() == original
    assert json.loads(original)["$schema"].startswith("https://inlang.com/")


def test_a_phrase_not_yet_translated_stays_untranslated_through_the_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its empty cell imports as no translation, so the report reads it in
    English, never as an empty phrase; legacy's empty translations stay empty."""
    for tag in ("en", "ca"):
        shutil.copy(cli.MESSAGES / f"{tag}.json", tmp_path / f"{tag}.json")
    monkeypatch.setattr(cli, "MESSAGES", tmp_path)
    out = io.StringIO()
    cli.export("ca", out)
    (tmp_path / "ca.csv").write_text(out.getvalue(), encoding="utf-8")
    assert ",About these figures,\r\n" in out.getvalue()
    assert cli.import_("ca", tmp_path / "ca.csv") == 0
    imported = json.loads((tmp_path / "ca.json").read_text(encoding="utf-8"))
    assert "about_figures" not in imported
    assert "translation_names" in imported
