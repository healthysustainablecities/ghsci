"""Tier 2 — the reviewer's spreadsheet of the app's translations: it round-trips,
records approvals, rebuilds plurals, and refuses a wrong row without writing."""

from __future__ import annotations

import csv
import io
import shutil
from pathlib import Path

import pytest

import scripts.translation_sheet as sheet

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
FILES = (
    "svelte/messages/en.json",
    "svelte/messages/es.json",
    "svelte/messages/es.review.json",
    "src/ghsci/i18n/app/es.json",
    "src/ghsci/i18n/app/es.review.json",
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A copy of the catalogues the sheet reads and writes."""
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / name, tmp_path / name)
    return tmp_path


def _rows(root: Path) -> list[dict[str, str]]:
    out = io.StringIO()
    sheet.export("es", out, root)
    return list(csv.DictReader(io.StringIO(out.getvalue())))


def _import(root: Path, rows: list[dict[str, str]]) -> list[str]:
    source = io.StringIO()
    writer = csv.DictWriter(source, sheet.COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    source.seek(0)
    return sheet.import_("es", source, root)


def _row(rows: list[dict[str, str]], catalogue: str, key: str) -> dict[str, str]:
    return next(r for r in rows if r["catalogue"] == catalogue and r["key"] == key)


def test_an_unchanged_sheet_round_trips_byte_for_byte(root: Path) -> None:
    before = {name: (root / name).read_bytes() for name in FILES}
    assert _import(root, _rows(root)) == []
    assert {name: (root / name).read_bytes() for name in FILES} == before


def test_a_review_lands_in_both_catalogues(root: Path) -> None:
    rows = _rows(root)
    _row(rows, "web", "topbar_switch_project").update(
        translation="Cambiar de proyecto", status="approved"
    )
    _row(rows, "server", "layer.network").update(status="approved")
    assert _import(root, rows) == []

    reread = _rows(root)
    running = _row(reread, "web", "topbar_switch_project")
    assert (running["translation"], running["status"]) == (
        "Cambiar de proyecto",
        "approved",
    )
    assert _row(reread, "server", "layer.network")["status"] == "approved"
    assert _row(reread, "web", "topbar_close_project")["status"] == "draft"


def test_a_plural_has_a_row_per_form_and_is_approved_when_every_form_is(
    root: Path,
) -> None:
    rows = _rows(root)
    one = _row(rows, "web", "download_button[countPlural=one]")
    other = _row(rows, "web", "download_button[countPlural=other]")
    assert (one["english"], other["english"]) == (
        "Download {count} layer",
        "Download {count} layers",
    )
    one.update(status="approved")
    assert _import(root, rows) == []
    assert (
        _row(_rows(root), "web", "download_button[countPlural=one]")["status"]
        == "draft"
    )

    other.update(translation="Descargar las {count} capas", status="approved")
    assert _import(root, rows) == []
    reread = _rows(root)
    assert _row(reread, "web", "download_button[countPlural=other]")["translation"] == (
        "Descargar las {count} capas"
    )
    assert (
        _row(reread, "web", "download_button[countPlural=one]")["status"] == "approved"
    )


def test_an_empty_translation_removes_the_message(root: Path) -> None:
    rows = _rows(root)
    _row(rows, "web", "topbar_switch_project").update(translation="", status="")
    assert _import(root, rows) == []
    assert _row(_rows(root), "web", "topbar_switch_project")["translation"] == ""
    assert (
        '"topbar_switch_project"'
        not in (root / "svelte/messages/es.review.json").read_text()
    )


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"translation": "Descargar capas"}, "needs the placeholders"),
        ({"english": "Download layers"}, "English changed"),
        ({"status": "ok"}, "is not draft or approved"),
    ],
)
def test_a_wrong_row_writes_nothing(
    root: Path, change: dict[str, str], problem: str
) -> None:
    before = {name: (root / name).read_bytes() for name in FILES}
    rows = _rows(root)
    _row(rows, "web", "download_button[countPlural=other]").update(change)
    problems = _import(root, rows)
    assert any(problem in p for p in problems), problems
    assert {name: (root / name).read_bytes() for name in FILES} == before


def test_a_key_the_app_does_not_have_is_refused(root: Path) -> None:
    rows = _rows(root) + [
        {
            "catalogue": "web",
            "key": "no_such_key",
            "english": "x",
            "translation": "y",
            "status": "draft",
        }
    ]
    assert _import(root, rows) == ["web no_such_key: no such message"]


def test_only_a_language_to_translate_into() -> None:
    with pytest.raises(SystemExit):
        sheet.main(["export", "en"])
