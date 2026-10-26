"""Hand the catalogue to translators as a spreadsheet, and take it back.

    python -m ghsci.i18n export fa > fa.csv     # key, English, translation
    python -m ghsci.i18n import fa fa.csv       # writes messages/fa.json

The CSV opens in any spreadsheet program. Import replaces the language's
translations with the CSV's ``translation`` column, verbatim: an empty cell stays
empty (legacy's meaning, e.g. no translator names), and a key left out of the CSV
is dropped, so the report falls back to the parent language. A phrase the
language has no translation of yet is exported with an empty cell, and an empty
cell imports as no translation for it, never as an empty one. An unchanged CSV
round-trips byte for byte. The result is reviewed and merged like any other
change.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

MESSAGES = Path(__file__).resolve().parent / "messages"
SCHEMA = "https://inlang.com/schema/inlang-message-format"


def _load(tag: str) -> dict[str, str]:
    path = MESSAGES / f"{tag}.json"
    if not path.is_file():
        return {}
    messages: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    messages.pop("$schema", None)
    return messages


def export(tag: str, out: object = sys.stdout) -> None:
    english, current = _load("en"), _load(tag)
    writer = csv.writer(out)  # type: ignore[arg-type]
    writer.writerow(["key", "english", "translation"])
    for key, text in english.items():
        writer.writerow([key, text, current.get(key, "")])


def import_(tag: str, source: Path) -> int:
    english, current = _load("en"), _load(tag)
    with source.open(encoding="utf-8", newline="") as f:
        rows = {r["key"]: r["translation"] for r in csv.DictReader(f)}
    unknown = sorted(set(rows) - set(english))
    if unknown:
        sys.stderr.write(f"unknown keys, not imported: {unknown}\n")
        return 1
    messages = {"$schema": SCHEMA} | {
        k: rows[k] for k in english if k in rows and (rows[k] or k in current)
    }
    (MESSAGES / f"{tag}.json").write_text(
        json.dumps(messages, ensure_ascii=False, indent="\t") + "\n", encoding="utf-8"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ghsci.i18n")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("export").add_argument("tag")
    imp = sub.add_parser("import")
    imp.add_argument("tag")
    imp.add_argument("csv", type=Path)
    args = parser.parse_args(argv)
    if args.command == "export":
        export(args.tag)
        return 0
    return import_(args.tag, args.csv)


if __name__ == "__main__":
    sys.exit(main())
