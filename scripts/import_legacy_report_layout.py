"""Import legacy GHSCI's spatial report layout into ghsci's report template.

Legacy positions every element of its PDF reports in a spreadsheet: the
``spatial_ee`` sheet of ``process/configuration/templates/_report_configuration.xlsx``
(global-indicators, branch ``earth-engine``), one row per element (fpdf2 ``FlexTemplate``: name, page,
type, box in mm, font size and style, colours, alignment, draw priority). This
script writes it out as ``src/ghsci/reports/templates/spatial/layout.yaml``,
which the Typst template reads.

What it changes, all as legacy's own code does before drawing (``_utils.py``
``pdf_template_setup`` :2254-2344, ``format_pages`` :2347-2360):

- rows on page -999 are never drawn, so they are left out;
- every text element whose name ends in "blurb" is size 12;
- a blank foreground is black, a blank background is no fill;
- ``key`` is the message key for the element's name when the catalogue has one
  (``legacy_key``, as the translation import made the keys).

Re-running on the same workbook writes a byte-identical file.

    uv run --no-project --with openpyxl python \\
        scripts/import_legacy_report_layout.py <legacy>/process/configuration/templates/_report_configuration.xlsx
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import openpyxl
from import_legacy_report_translations import legacy_key

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "ghsci" / "reports" / "templates" / "spatial" / "layout.yaml"
MESSAGES = ROOT / "src" / "ghsci" / "i18n" / "messages" / "en.json"
DRAWN_PAGES = range(1, 17)


def main(workbook: Path) -> int:
    sheet = openpyxl.load_workbook(workbook, read_only=True, data_only=True)[
        "spatial_ee"
    ]
    rows = list(sheet.iter_rows(values_only=True))
    header = list(rows[0])
    keys = set(json.loads(MESSAGES.read_text(encoding="utf-8")))
    lines = [
        "# Legacy GHSCI's spatial report layout (global-indicators earth-engine 9bdbad12,",
        "# _report_configuration.xlsx, sheet 'spatial_ee'), written by",
        "# scripts/import_legacy_report_layout.py. Units: mm from the top-left of an A4",
        "# page. A text box's height (y2 - y1) is its LINE height: text flows down past",
        "# y2, as fpdf2's multi_cell does. Elements draw in priority order (then sheet",
        "# order); `row` is the sheet row.",
        "elements:",
    ]
    count = 0
    for number, values in enumerate(rows[1:], start=2):
        r = dict(zip(header, values, strict=True))
        if r["name"] is None or r["page"] not in DRAWN_PAGES:
            continue
        name = str(r["name"])
        element: dict[str, object] = {
            "row": number,
            "page": int(r["page"]),
            "name": name,
            "type": r["type"],
            "box": [r["x1"], r["y1"], r["x2"], r["y2"]],
            "priority": int(r["priority"] or 0),
        }
        if legacy_key(name) in keys:
            element["key"] = legacy_key(name)
        if r["type"] in ("T", "W"):
            size = 12 if r["type"] == "T" and name.endswith("blurb") else r["size"]
            element |= {
                "size": size,
                "bold": bool(r["bold"]),
                "italic": bool(r["italic"]),
                "fg": r["foreground"] or "000000",
                "bg": r["background"] or None,
                "align": r["align"] or "L",
                "multiline": bool(r["multiline"]),
            }
            if r["text"]:
                element["text"] = str(r["text"])
            if r["type"] == "W" and r["link"] and str(r["link"]).strip():
                element["link"] = str(r["link"]).strip()
        elif r["type"] in ("B", "L"):
            element |= {
                "size": r["size"] or 0,
                "fg": r["foreground"] or "000000",
                "bg": r["background"] or None,
            }
        lines.append("- " + json.dumps(element, ensure_ascii=False))
        count += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{count} elements on pages 1-16 -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
