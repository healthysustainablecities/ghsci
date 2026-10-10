"""The languages the web app speaks: which ones, and how a request picks one.

``languages.json`` lists them, each with a status, and the web build reads the
same file, so the server and the app agree on what exists:

- ``stable``: every string reviewed by a native speaker;
- ``beta``: the high-priority strings reviewed, the rest shows in English;
- ``preview``: drafts nobody has reviewed yet. Offered only by a deployment that
  lists the tag in ``i18n.preview_languages`` (development, staging), and never
  picked from the browser's languages.

Every app language is also a report language (``SHIPPED``), so the language a
user picks is one the report can follow.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Literal

from babel import Locale, UnknownLocaleError

from ghsci.i18n import BASE_LOCALE, fallback_chain

Status = Literal["stable", "beta", "preview"]


@dataclass(frozen=True)
class UiLanguage:
    tag: str
    """BCP 47, as the report catalogue spells it (``es``, ``zh-Hant``)."""
    status: Status

    @property
    def name(self) -> str:
        """The language in its own words: "English", "español", "中文 (繁體)"."""
        return Locale.parse(self.tag, sep="-").get_display_name() or self.tag

    @property
    def direction(self) -> Literal["ltr", "rtl"]:
        return Locale.parse(self.tag, sep="-").text_direction  # type: ignore[return-value]


@cache
def ui_languages() -> tuple[UiLanguage, ...]:
    """Every language the app has a catalogue for, base language first."""
    text = resources.files(__package__).joinpath("languages.json").read_text("utf-8")
    return tuple(
        UiLanguage(tag=entry["tag"], status=entry["status"])
        for entry in json.loads(text)
    )


def offered(preview: Collection[str] = ()) -> list[UiLanguage]:
    """The languages a user may choose: the stable and beta ones, plus the
    preview ones this deployment lists."""
    return [
        language
        for language in ui_languages()
        if language.status != "preview" or language.tag in preview
    ]


def negotiate(accept_language: str | None, offered: Sequence[str]) -> str | None:
    """The offered tag that best serves an ``Accept-Language`` header, or None.

    Each requested language, most preferred first, is expanded with its likely
    script and region and walked up CLDR's parents: ``zh-TW`` becomes
    ``zh-Hant-TW`` and finds ``zh-Hant``, ``es-MX`` finds ``es-419`` and then
    ``es``. Babel's ``negotiate_locale`` only trims the region, so it sends
    ``zh-TW`` to Simplified Chinese and never reaches ``es-419``. A traditional
    script never falls back to the simplified one, as in CLDR.
    """
    by_key = {tag.lower(): tag for tag in offered}
    for requested in _ranges(accept_language):
        for candidate in _chain(requested):
            match = by_key.get(candidate.lower())
            if match is not None:
                return match
    return None


def _ranges(header: str | None) -> list[str]:
    """The header's language ranges, most preferred first (RFC 9110 §12.5.4):
    ordered by ``q``, ties in header order; ``q=0`` and ``*`` dropped."""
    weighted: list[tuple[float, int, str]] = []
    for position, part in enumerate((header or "").split(",")):
        tag, _, parameters = part.strip().partition(";")
        weight = 1.0
        for parameter in parameters.split(";"):
            name, _, value = parameter.strip().partition("=")
            if name.strip().lower() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        if tag and tag != "*" and weight > 0:
            weighted.append((-weight, position, tag))
    return [tag for _, _, tag in sorted(weighted)]


def _chain(tag: str) -> list[str]:
    """``tag`` with its likely subtags, then its CLDR parents. English closes the
    chain only for an English request, so ``fr, es`` tries Spanish before the
    base language."""
    try:
        locale = Locale.parse(tag, sep="-")
    except (ValueError, UnknownLocaleError):
        return []
    chain = fallback_chain(str(locale).replace("_", "-"))
    return chain if locale.language == BASE_LOCALE else chain[:-1]


__all__ = ["Status", "UiLanguage", "negotiate", "offered", "ui_languages"]
