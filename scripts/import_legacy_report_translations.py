"""Import legacy GHSCI's report translations into ghsci's message catalogue.

Legacy GHSCI keeps every report phrase, in 31 languages, in one spreadsheet:
the ``languages`` sheet of ``process/configuration/templates/_report_configuration.xlsx``
(global-indicators). This script writes it out as inlang message-format files,
``src/ghsci/i18n/messages/<BCP 47 tag>.json``, one per language.

- Keys: legacy's phrase names, made into identifiers (``legacy_key``). A
  placeholder naming another phrase is rewritten the same way, and
  ``{config[population][name]}`` becomes ``{population_name}``; the rest
  (``{city_name}``, ``{percent}``, ...) are filled by the report at render time.
- Languages: legacy's column names map to BCP 47 tags (``COLUMNS``). Legacy's
  ``language_code`` row is not used: it is wrong for Ukrainian ("en") and cannot
  tell the two Spanish or the two Portuguese columns apart.
- Values are copied verbatim; an empty cell becomes "" (legacy renders it as
  empty, e.g. ``translation_names`` where nobody translated). Data defects are
  printed, not fixed.
- Re-running on the same workbook rewrites byte-identical files.

Run it with openpyxl supplied on the fly (it is not a ghsci dependency):

    uv run --no-project --with openpyxl python scripts/import_legacy_report_translations.py \\
        <legacy checkout>/process/configuration/templates/_report_configuration.xlsx
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import openpyxl

OUT = Path(__file__).resolve().parents[1] / "src" / "ghsci" / "i18n" / "messages"
COLUMNS = {
    "English": "en",
    "Arabic": "ar",
    "Catalan": "ca",
    "Chinese - Simplified": "zh",
    "Chinese - Traditional": "zh-Hant",
    "Croation": "hr",
    "Czech": "cs",
    "Danish": "da",
    "Dutch": "nl",
    "Finnish": "fi",
    "French": "fr",
    "German": "de",
    "Greek": "el",
    "Hausa": "ha",
    "Hindi": "hi",
    "Indonesian": "id",
    "Italian": "it",
    "Japanese": "ja",
    "Korean": "ko",
    "Māori": "mi",
    "Nepali": "ne",
    "Persian": "fa",
    "Portuguese - Brazil": "pt",
    "Portuguese - Portugal": "pt-PT",
    "Spanish - Latin America": "es-419",
    "Spanish - Spain": "es",
    "Tamil": "ta",
    "Thai": "th",
    "Turkish": "tr",
    "Ukrainian": "uk",
    "Vietnamese": "vi",
}
# Bookkeeping rows of the sheet, not phrases.
META = {"version_date", "validated", "language_code"}
# Placeholders legacy fills with Python attribute lookups, renamed to plain names.
RENAMES = {"config[population][name]": "population_name"}
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


def legacy_key(name: str) -> str:
    """A legacy phrase name as a message key: lower case, runs of anything but
    letters and digits become one underscore."""
    return re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_")


def main(workbook: Path) -> int:
    sheet = openpyxl.load_workbook(workbook, read_only=True, data_only=True)[
        "languages"
    ]
    rows = list(sheet.iter_rows(values_only=True))
    header = [str(h).strip() if h is not None else "" for h in rows[0]]
    col = {h: i for i, h in enumerate(header)}
    assert set(COLUMNS) <= set(col), sorted(set(COLUMNS) - set(col))
    names = [str(r[col["name"]]) for r in rows[1:] if r[col["name"]] is not None]
    keys = {n: legacy_key(n) for n in names}
    clashes = len(set(keys.values())) != len(keys)
    assert not clashes, "two legacy names map to one key"

    validated = {}
    report: list[str] = []
    for column, tag in COLUMNS.items():
        messages: dict[str, str] = {
            "$schema": "https://inlang.com/schema/inlang-message-format"
        }
        for r in rows[1:]:
            name = r[col["name"]]
            if name is None:
                continue
            name = str(name)
            value = r[col[column]]
            if name == "validated":
                validated[tag] = value == 1
            if name in META:
                continue
            text = "" if value is None else str(value)
            text = PLACEHOLDER.sub(
                lambda m: (
                    "{" + RENAMES.get(m[1], keys.get(m[1], m[1])) + "}"
                    if m[1] in keys or m[1] in RENAMES
                    else m[0]
                ),
                text,
            )
            messages[keys[name]] = text
            if text == "":
                report.append(f"empty: {tag} {keys[name]}")
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{tag}.json").write_text(
            json.dumps(messages, ensure_ascii=False, indent="\t") + "\n",
            encoding="utf-8",
        )

    en = json.loads((OUT / "en.json").read_text(encoding="utf-8"))
    for tag in COLUMNS.values():
        other = json.loads((OUT / f"{tag}.json").read_text(encoding="utf-8"))
        for key, text in en.items():
            want = set(PLACEHOLDER.findall(text))
            got = set(PLACEHOLDER.findall(other.get(key, "")))
            if other.get(key) and want != got:
                report.append(
                    f"placeholders differ: {tag} {key}: en {sorted(want)} vs {sorted(got)}"
                )
    print(f"{len(names) - len(META)} phrases x {len(COLUMNS)} languages -> {OUT}")
    print("validated:", " ".join(t for t, v in validated.items() if v))
    print("\n".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
