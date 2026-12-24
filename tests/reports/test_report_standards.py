from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pypdf
import pytest

from ghsci.i18n import SHIPPED
from ghsci.settings.reporting import ReportingConfig
from tests._support.reports import DEPLOYMENT_FONTS, las_palmas_context, render

pytestmark = pytest.mark.reports


def _failures(flavour: str, pdfs: list[Path]) -> dict[str, list[str]]:
    """veraPDF's failed rules per file, for files that are not compliant."""
    verapdf = os.environ.get("VERAPDF") or shutil.which("verapdf")
    if not verapdf:
        pytest.fail("veraPDF not found: set VERAPDF or put verapdf on PATH")
    run = subprocess.run(
        [verapdf, "--flavour", flavour, "--format", "json", *map(str, pdfs)],
        capture_output=True,
        text=True,
        timeout=240,  # under pytest-timeout's 300 s (Makefile)
        check=False,
    )
    jobs = json.loads(run.stdout)["report"]["jobs"]
    assert len(jobs) == len(pdfs), run.stderr
    return {
        Path(job["itemDetails"]["name"]).name: [
            f"{rule['clause']}-{rule['testNumber']}: {rule['description']}"
            for result in job["validationResult"]
            for rule in result["details"]["ruleSummaries"]
            if rule["status"] == "failed"
        ]
        or [result["statement"] for result in job["validationResult"]]
        for job in jobs
        if not all(result["compliant"] for result in job["validationResult"])
    }


def _deployment_fonts() -> tuple[Path, ...]:
    """The CJK fonts, installed as a release installs them."""
    fonts = os.environ.get("GHSCI_TEST_REPORT_FONTS")
    if not fonts:
        pytest.fail(
            "the reports' CJK fonts are missing: run deploy/install-report-fonts.sh "
            "<dir> and set GHSCI_TEST_REPORT_FONTS=<dir>"
        )
    return (Path(fonts),)


@pytest.fixture(scope="module")
def pdfs(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    out = tmp_path_factory.mktemp("reports")
    context = las_palmas_context()
    paths = []
    for tag in sorted(SHIPPED):
        fonts = _deployment_fonts() if tag in DEPLOYMENT_FONTS else ()
        path = out / f"spatial.{tag}.pdf"
        path.write_bytes(render(context, tag, fonts))
        paths.append(path)
    # A Chinese name in an English report: two font families in one document.
    mixed = out / "spatial.en-cjk.pdf"
    named = las_palmas_context(city_name="广州", reporting=ReportingConfig())
    mixed.write_bytes(render(named, "en", _deployment_fonts()))
    return [*paths, mixed]


def test_cjk_figure_text_is_measured_in_the_deployment_s_fonts() -> None:
    """Without them a CJK label would be laid out at the width of its missing
    glyphs."""
    from ghsci.reports.figures import text_widths
    from ghsci.reports.view import FONT_STACKS

    label = ("目標閾値",)
    fonts = tuple(FONT_STACKS["Jpan"])
    with_fonts = text_widths(label, fonts, 11, _deployment_fonts())
    assert with_fonts != text_widths(label, fonts, 11)
    assert with_fonts[0] == pytest.approx(4 * 11, rel=0.05)  # four full-width glyphs


@pytest.mark.parametrize("flavour", ["ua1", "2a"])
def test_every_language_passes_verapdf(pdfs: list[Path], flavour: str) -> None:
    assert _failures(flavour, pdfs) == {}


def test_an_untagged_pdf_fails(tmp_path: Path) -> None:
    """The check above can fail: a plain PDF is neither."""
    writer = pypdf.PdfWriter()
    writer.add_blank_page(595, 842)
    plain = tmp_path / "plain.pdf"
    with plain.open("wb") as handle:
        writer.write(handle)
    assert set(_failures("ua1", [plain])) == {"plain.pdf"}
