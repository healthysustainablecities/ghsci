"""Report text in many languages: one message catalogue, CLDR formatting.

Messages live in ``messages/<BCP 47 tag>.json``, in the inlang message format
the web UI's Paraglide also reads. They were imported from legacy GHSCI's
report spreadsheet (``scripts/import_legacy_report_translations.py``).

A ``Catalogue`` serves one requested tag. A message missing there falls back
along CLDR's parent chain to English (``es-MX`` -> ``es-419`` -> ``es`` ->
``en``); numbers are always formatted for the tag that was asked for, through
Babel's CLDR data, never by hand.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from functools import cache
from importlib import resources
from typing import Any, Literal

from babel import Locale
from babel.core import get_global
from babel.numbers import format_decimal, format_percent
from babel.units import format_unit

BASE_LOCALE = "en"

SHIPPED: tuple[str, ...] = (
    "en", "ca", "es", "es-419", "fa", "it", "ja", "pt", "pt-PT", "tr", "vi", "zh", "zh-Hant",
)  # fmt: skip
"""The languages a report can be requested in: the ones legacy GHSCI marks
validated (``validated == 1`` in its spreadsheet). The other imported files wait
for a reviewer."""

# Digits of the CLDR numbering systems the catalogue's languages use by default.
# Babel ships each system's symbols (decimal, group, percent sign) but formats
# with Latin digits, so they are swapped in after formatting.
# ponytail: covers the shipped languages' systems; ICU (PyICU or icu4py) would
# replace the table if a language with another system ships.
_DIGITS = {"arab": "٠١٢٣٤٥٦٧٨٩", "arabext": "۰۱۲۳۴۵۶۷۸۹", "deva": "०१२३४५६७८९"}
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def fallback_chain(tag: str) -> list[str]:
    """``tag`` and its CLDR parents, ending with English: ``es-MX`` gives
    ``["es-MX", "es-419", "es", "en"]``, ``zh-Hant-HK`` gives
    ``["zh-Hant-HK", "zh-Hant", "en"]``."""
    parents: Mapping[str, str] = get_global("parent_exceptions")
    likely: Mapping[str, str] = get_global("likely_subtags")
    chain = [tag]
    current = tag.replace("-", "_")
    while True:
        parent = parents.get(current) or (
            current.rsplit("_", 1)[0] if "_" in current else "root"
        )
        # CLDR parents a script other than the language's usual one to root
        # (zh-Hant is not zh, which is Simplified); Babel's table omits these.
        language, _, script = current.partition("_")
        if parent == language and len(script) == 4 and script.istitle():
            if likely.get(language, "").split("_")[1:2] != [script]:
                parent = "root"
        if parent == "root":
            break
        chain.append(parent.replace("_", "-"))
        current = parent
    return list(dict.fromkeys([*chain, BASE_LOCALE]))


@cache
def _messages(tag: str) -> dict[str, Any]:
    path = resources.files(__package__).joinpath("messages", f"{tag}.json")
    if not path.is_file():
        return {}
    messages: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    messages.pop("$schema", None)
    return messages


class Catalogue:
    """The messages and number formats of one requested language tag."""

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.locale = Locale.parse(tag, sep="-")
        self.messages: dict[str, Any] = {}
        for t in reversed(fallback_chain(tag)):  # most specific wins
            self.messages.update(_messages(t))
        self.direction: str = self.locale.text_direction  # "ltr" | "rtl"
        self._numbering: str = self.locale.default_numbering_system

    def translates(self, key: str) -> bool:
        """Whether ``key`` is in this language (or a parent of it short of
        English), rather than read in English."""
        return any(key in _messages(t) for t in fallback_chain(self.tag)[:-1])

    def t(self, key: str, **args: Any) -> str:
        """Message ``key`` with its ``{placeholders}`` filled.

        A placeholder is filled from ``args``, else from the message of that
        name (legacy phrases embed one another, one level deep). Numbers are
        formatted for this language. A missing key or placeholder raises.
        """
        message = self.messages[key]
        if isinstance(message, list):  # an inlang variant: one plural selector
            message = self._plural_variant(message[0], args)
        return _PLACEHOLDER.sub(lambda m: self._fill(m[1], args), message)

    def _fill(self, name: str, args: dict[str, Any]) -> str:
        if name in args:
            value = args[name]
            return self.number(value) if isinstance(value, int | float) else str(value)
        return str(self.messages[name])

    def _plural_variant(self, variant: dict[str, Any], args: dict[str, Any]) -> str:
        (selector,) = variant["selectors"]
        (declaration,) = [
            d for d in variant["declarations"] if d.startswith(f"local {selector} = ")
        ]
        argument = declaration.split("=", 1)[1].split(":")[0].strip()
        category = self.locale.plural_form(args[argument])
        match: dict[str, str] = variant["match"]
        return match.get(f"{selector}={category}", match[f"{selector}=other"])

    def _digits(self, text: str) -> str:
        digits = _DIGITS.get(self._numbering)
        return text.translate(str.maketrans("0123456789", digits)) if digits else text

    def number(self, value: float, pattern: str = "#,##0") -> str:
        """``value`` in this language's digits and separators."""
        return self._digits(
            format_decimal(
                value, pattern, locale=self.locale, numbering_system="default"
            )
        )

    def percent(self, value_0_100: float, decimals: int = 1) -> str:
        """A 0-100 value as a percentage, the way legacy GHSCI formats it.

        Rounded first, then formatted with the locale's percent unit
        (legacy ``_utils.py:797-799``): "99.2%", "99,2 %" (es, no-break space).
        """
        pattern = "0" + ("." + "0" * decimals if decimals else "")
        text = format_decimal(
            round(value_0_100, decimals),
            pattern,
            locale=self.locale,
            numbering_system="default",
        )
        return self._digits(
            format_unit(text, "percent", length="short", locale=self.locale)
        )

    def percent_pattern(self, value_0_100: float) -> str:
        """A 0-100 value with the locale's own percent pattern and one decimal,
        as legacy's access-profile labels print it (``ghsci.py`` :3638-3650):
        "69.5%", "69,5 %", "%69,5"."""
        pattern = copy.copy(self.locale.percent_formats[None])
        pattern.frac_prec = (1, 1)
        return self._digits(
            format_percent(
                value_0_100 / 100,
                format=pattern,
                locale=self.locale,
                numbering_system="default",
            )
        )

    def unit(
        self,
        value: float,
        unit: str,
        length: Literal["short", "long", "narrow"] = "short",
    ) -> str:
        """``value`` with a CLDR unit (``"kilometer"``, ``"area-hectare"``):
        "3 km", "1.5 hectares".

        Where the locale has no pattern for ``length``, Babel prints the raw unit
        id ("1.5 area-hectare" in zh, long); the next length that has one is used.
        """
        lengths: list[Literal["short", "long", "narrow"]] = [
            length,
            "short",
            "long",
            "narrow",
        ]
        for each in dict.fromkeys(lengths):
            text = format_unit(
                value, unit, length=each, locale=self.locale, numbering_system="default"
            )
            if not text.endswith(f" {unit}"):
                break
        return self._digits(text)


__all__ = ["BASE_LOCALE", "SHIPPED", "Catalogue", "fallback_chain"]
