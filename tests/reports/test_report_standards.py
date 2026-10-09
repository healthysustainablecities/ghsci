from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pypdf
import pytest

from ghsci.i18n import SHIPPED
from ghsci.reports.render import render_pdf
from ghsci.reports.view import build_view
from tests._support.reports import DEPLOYMENT_FONTS, las_palmas_context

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
        timeout=600,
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


@pytest.fixture(scope="module")
def pdfs(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    out = tmp_path_factory.mktemp("reports")
    context = las_palmas_context()
    paths = []
    for tag in sorted(set(SHIPPED) - DEPLOYMENT_FONTS):
        path = out / f"spatial.{tag}.pdf"
        path.write_bytes(render_pdf(build_view(context, tag)))
        paths.append(path)
    return paths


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
