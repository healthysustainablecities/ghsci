"""The app's translations as one spreadsheet for a reviewer, and back.

    python scripts/translation_sheet.py export es > es.csv
    python scripts/translation_sheet.py import es es.csv

One row per message, from both of the app's catalogues: the web app's
(``svelte/messages``) and the API's own words (``src/ghsci/i18n/app``). Columns:
where it lives, its key, the English, the translation, and its review status. A
reviewer corrects the translation and sets ``approved`` once a native speaker
stands behind it; ``draft`` (or empty) is anything else. Import writes the
translations and the review files back, in the catalogues' own order and format,
so an unchanged sheet round-trips byte for byte.

A plural message has a row per form, ``download_button[countPlural=one]``; it is
approved when every form is. An empty translation removes the message, which then
reads in English. Import changes nothing when a row is wrong: a key the app does
not have, English that changed since the export (the approval was for other
words), a translation whose ``{placeholders}`` differ, or an unknown status.

The report's phrases have their own sheet: ``python -m ghsci.i18n``.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

_REPO = Path(__file__).resolve().parents[1]
SCHEMA = "https://inlang.com/schema/inlang-message-format"
COLUMNS = ["catalogue", "key", "english", "translation", "status"]
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_FORM = re.compile(r"^(?P<key>\w+)\[(?P<form>[^\]]+)\]$")


@dataclass(frozen=True)
class Catalogue:
    name: str
    folder: Path
    english: dict[str, Any]
    """Key → English: a string, or inlang variants for a plural."""


def catalogues(root: Path = _REPO) -> list[Catalogue]:
    from ghsci.api.vocabulary import english

    web = _load(root / "svelte/messages/en.json")
    return [
        Catalogue("web", root / "svelte/messages", web),
        Catalogue("server", root / "src/ghsci/i18n/app", english()),
    ]


def _load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    data.pop("$schema", None)
    return data


def _forms(key: str, message: Any) -> Iterator[tuple[str, str]]:
    """(row key, text) for each form of ``message``."""
    if isinstance(message, str):
        yield key, message
        return
    for form, text in message[0]["match"].items():
        yield f"{key}[{form}]", text


def export(tag: str, out: TextIO, root: Path = _REPO) -> None:
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for catalogue in catalogues(root):
        translated = _load(catalogue.folder / f"{tag}.json")
        review = _load(catalogue.folder / f"{tag}.review.json")
        for key, english in catalogue.english.items():
            current = dict(_forms(key, translated[key])) if key in translated else {}
            for row_key, text in _forms(key, english):
                writer.writerow(
                    [
                        catalogue.name,
                        row_key,
                        text,
                        current.get(row_key, ""),
                        review.get(key, "draft") if key in translated else "",
                    ]
                )


def import_(tag: str, source: TextIO, root: Path = _REPO) -> list[str]:
    """Write the sheet into ``tag``'s catalogues and review files; the problems
    instead, and nothing written, when a row is wrong."""
    reader = csv.DictReader(source)
    if reader.fieldnames != COLUMNS:
        return [f"columns must be {COLUMNS}, not {reader.fieldnames}"]
    rows: dict[tuple[str, str], dict[str, str]] = {}
    for row in reader:
        rows[(row["catalogue"], row["key"])] = row

    problems: list[str] = []
    writes: dict[Path, dict[str, Any]] = {}
    for catalogue in catalogues(root):
        messages: dict[str, Any] = {}
        review: dict[str, str] = {}
        for key, english in catalogue.english.items():
            forms = list(_forms(key, english))
            got = [rows.pop((catalogue.name, row_key), None) for row_key, _ in forms]
            if all(row is None or not row["translation"] for row in got):
                continue
            where = f"{catalogue.name} {key}"
            texts: list[str] = []
            statuses: set[str] = set()
            for (row_key, text), row in zip(forms, got, strict=True):
                if row is None or not row["translation"]:
                    problems.append(f"{where}: {row_key} has no translation")
                    continue
                if row["english"] != text:
                    problems.append(f"{where}: the English changed since the export")
                if _placeholders(row["translation"]) != _placeholders(text):
                    problems.append(
                        f"{where}: {row_key} needs the placeholders "
                        f"{_placeholders(text) or 'none'}"
                    )
                status = row["status"] or "draft"
                if status not in ("draft", "approved"):
                    problems.append(
                        f"{where}: status {status!r} is not draft or approved"
                    )
                statuses.add(status)
                texts.append(row["translation"])
            if len(texts) == len(forms):
                messages[key] = (
                    texts[0] if isinstance(english, str) else _plural(english, texts)
                )
                review[key] = "approved" if statuses == {"approved"} else "draft"
        writes[catalogue.folder / f"{tag}.json"] = messages
        writes[catalogue.folder / f"{tag}.review.json"] = review

    problems += [f"{name} {key}: no such message" for name, key in rows]
    if problems:
        return problems
    for path, data in writes.items():
        # Definition-derived vocabulary may be discovered in a different order.
        # Preserve the catalogue's own order; append only genuinely new keys.
        existing = _load(path)
        data = {**{key: data[key] for key in existing if key in data}, **data}
        path.write_text(_dumps(data), encoding="utf-8")
    return []


def _placeholders(text: str) -> list[str]:
    return sorted(set(_PLACEHOLDER.findall(text)))


def _plural(english: list[dict[str, Any]], texts: list[str]) -> list[dict[str, Any]]:
    variant = english[0]
    return [{**variant, "match": dict(zip(variant["match"], texts, strict=True))}]


def _dumps(messages: dict[str, Any]) -> str:
    """The catalogue as Prettier leaves it (tabs, one key per line): a list of
    strings stays on one line while it fits the print width, else one per line."""
    return _json({"$schema": SCHEMA, **messages}, 0) + "\n"


#: Prettier's ``printWidth`` and default ``tabWidth`` (svelte/.prettierrc).
_PRINT_WIDTH = 100
_TAB_WIDTH = 2


def _json(value: Any, depth: int, used: int = 0) -> str:
    """``value`` at ``depth`` tabs; ``used`` is the width already taken on its line."""
    inner = "\t" * (depth + 1)
    if isinstance(value, dict):
        items = (
            f"{inner}{json.dumps(k)}: "
            + _json(v, depth + 1, (depth + 1) * _TAB_WIDTH + len(json.dumps(k)) + 2)
            for k, v in value.items()
        )
        return "{\n" + ",\n".join(items) + "\n" + "\t" * depth + "}"
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        strings = [json.dumps(item, ensure_ascii=False) for item in value]
        one_line = "[" + ", ".join(strings) + "]"
        if used + len(one_line) + 1 <= _PRINT_WIDTH:
            return one_line
        return (
            "[\n" + ",\n".join(inner + s for s in strings) + "\n" + "\t" * depth + "]"
        )
    if isinstance(value, list):
        items = (
            inner + _json(item, depth + 1, (depth + 1) * _TAB_WIDTH) for item in value
        )
        return "[\n" + ",\n".join(items) + "\n" + "\t" * depth + "]"
    return json.dumps(value, ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python scripts/translation_sheet.py")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("export").add_argument("tag")
    imp = sub.add_parser("import")
    imp.add_argument("tag")
    imp.add_argument("csv", type=Path)
    args = parser.parse_args(argv)
    from ghsci.i18n import BASE_LOCALE
    from ghsci.i18n.languages import ui_languages

    tags = [language.tag for language in ui_languages() if language.tag != BASE_LOCALE]
    if args.tag not in tags:
        parser.error(f"{args.tag!r} is not a language to translate into; one of {tags}")
    if args.command == "export":
        export(args.tag, sys.stdout)
        return 0
    with args.csv.open(encoding="utf-8", newline="") as source:
        problems = import_(args.tag, source)
    for problem in problems:
        sys.stderr.write(problem + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
