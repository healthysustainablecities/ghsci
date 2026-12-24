"""Tier 2 — rendering the spatial report with Typst.

The PDF's own claims are checked here (pages, text, tags, language,
determinism). veraPDF's PDF/UA-1 and PDF/A-2a validation runs in the CI
"Reports" job.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

import pypdf
import pytest
import typst

from ghsci.i18n import SHIPPED
from ghsci.reports import render as R
from ghsci.reports.context import SCHEMA_VERSION, ReportAreas, ReportContext
from ghsci.reports.figures import report_files
from ghsci.reports.view import build_view
from ghsci.settings.reporting import ReportingConfig
from tests._support.reports import (
    DEPLOYMENT_FONTS,
    green_and_heat_maps,
    las_palmas_context,
    render,
)

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def pdfs() -> dict[str, bytes]:
    context = las_palmas_context()
    return {tag: render(context, tag) for tag in ("en", "es", "ca", "fa")}


@pytest.mark.parametrize("tag", ["en", "es", "ca", "fa"])
def test_thirteen_tagged_pages_in_the_reports_language(
    pdfs: dict[str, bytes], tag: str
) -> None:
    """Legacy's twelve, then "About these figures"."""
    reader = pypdf.PdfReader(io.BytesIO(pdfs[tag]))
    assert len(reader.pages) == 13
    root = reader.trailer["/Root"]
    assert bool(root["/MarkInfo"]["/Marked"])
    assert root["/Lang"].split("-")[0] == tag
    assert len(pdfs[tag]) < 5_000_000


def _overflowing(view: dict[str, Any], label: str = "<overflow>") -> list[Any]:
    """Single-line text elements cut off (figures left out: they are drawn
    from files this query does not have); or what the template marks ``label``."""
    view = view | {"figures": {}}
    template = Path(R.__file__).with_name("templates") / "spatial"
    found = typst.query(
        str(template / "report.typ"),
        label,
        field="value",
        root=str(template),
        font_paths=[str(Path(R.__file__).with_name("fonts"))],
        ignore_system_fonts=True,
        sys_inputs={"view": json.dumps(view, ensure_ascii=False)},
    )
    return list(json.loads(found))


@pytest.mark.parametrize("tag", sorted(set(SHIPPED) - DEPLOYMENT_FONTS))
def test_no_single_line_text_is_cut_off(tag: str) -> None:
    assert _overflowing(build_view(las_palmas_context(), tag)) == []


def test_a_cut_off_line_is_reported() -> None:
    view = build_view(las_palmas_context(), "en")
    view["texts"]["title_city"] = "Las Palmas de Gran Canaria " * 8
    assert set(_overflowing(view)) == {"title_city"}


def test_a_name_that_wraps_moves_the_cover_text_under_it() -> None:
    """The cover's name, country and year are 8 mm lines 12 mm apart: a name on
    three lines moves what is under it down two lines, and a name on one moves
    nothing."""
    assert _overflowing(build_view(las_palmas_context(), "en"), "<pushed>") == []
    long = las_palmas_context(
        city_name="Kirkcudbright and the Stewartry of Kirkcudbright Regional "
        "District Municipality",
        reporting=ReportingConfig(),
    )
    moved = dict(_overflowing(build_view(long, "en"), "<pushed>"))
    assert moved == {
        "country": 16,
        "year": 16,
        "title_series_line2": 16,
        "title_series_line1": 16,
        "disclaimer": 16,
    }


def test_a_refused_render_says_why_without_a_traceback(tmp_path: Path) -> None:
    """A name in a script no installed font has: Typst refuses the PDF (PDF/UA
    allows no missing glyph), and the failure a user reads is Typst's sentence."""
    context = las_palmas_context(city_name="กรุงเทพมหานคร", reporting=ReportingConfig())
    with pytest.raises(R.RenderFailed) as refused:
        R.render_in_subprocess(
            build_view(context, "en"), report_files(context), tmp_path / "th.pdf"
        )
    assert "could not be displayed" in str(refused.value)
    assert "Traceback" not in str(refused.value)


def test_the_text_is_in_the_pdf(pdfs: dict[str, bytes]) -> None:
    reader = pypdf.PdfReader(io.BytesIO(pdfs["en"]))
    page6 = " ".join(reader.pages[5].extract_text().split())
    assert "99.2% of the population in Las Palmas de Gran Canaria" in page6
    assert "Las Palmas de Gran Canaria" in reader.pages[0].extract_text()
    page7 = " ".join(reader.pages[6].extract_text().split())
    assert "Food market (69.5%)" in page7  # the access profile's labels are text
    assert {"Low", "Average", "High", "km"} <= set(
        reader.pages[5].extract_text().split()
    )
    assert "target threshold" in " ".join(reader.pages[7].extract_text().split())
    fa = pypdf.PdfReader(io.BytesIO(pdfs["fa"])).pages[0].extract_text()
    assert set("۲۰۲۵") <= set(fa)  # order-free: extractors reorder RTL runs


def test_the_about_page_follows_legacys_twelve(pdfs: dict[str, bytes]) -> None:
    about = " ".join(
        pypdf.PdfReader(io.BytesIO(pdfs["en"])).pages[12].extract_text().split()
    )
    assert about.startswith("About these figures Method legacy_v4_16")
    assert "© OpenStreetMap contributors. Licence: ODbL-1.0" in about
    assert "Interurban buses. Licence not stated." in about
    es = pypdf.PdfReader(io.BytesIO(pdfs["es"])).pages[12].extract_text()
    assert "Acerca de estas cifras" in es and "Licencia no indicada" in es
    without = pypdf.PdfReader(io.BytesIO(render(las_palmas_context(about=None), "en")))
    assert len(without.pages) == 12


def test_the_same_view_gives_the_same_bytes_quickly(pdfs: dict[str, bytes]) -> None:
    started = time.perf_counter()
    again = render(las_palmas_context(), "en")
    assert time.perf_counter() - started < 5.0
    assert again == pdfs["en"]


def test_report_files_stay_inside_the_compile_root() -> None:
    view = build_view(las_palmas_context(), "en")
    with pytest.raises(ValueError, match="outside the compile root"):
        R.render_pdf(view, files={"../escape.jpg": b"x"})


def test_the_command_line_writes_the_pdf_atomically(tmp_path: Path) -> None:
    view_path = tmp_path / "view.json"
    context = las_palmas_context()
    view_path.write_text(json.dumps(build_view(context, "en")))
    files = []
    for relative, data in report_files(context).items():
        (tmp_path / Path(relative).name).write_bytes(data)
        files.append(f"{relative}={tmp_path / Path(relative).name}")
    out = tmp_path / "report.pdf"
    assert R.main([str(view_path), str(out), *files]) == 0
    assert out.read_bytes().startswith(b"%PDF-")
    assert not list(tmp_path.glob("*.partial"))


def test_the_context_schema_is_committed() -> None:
    """A change to ``ReportContext`` must bump ``SCHEMA_VERSION`` and regenerate
    ``context.schema.json``:

        python -c 'import json; from ghsci.reports.context import ReportContext; \\
            print(json.dumps(ReportContext.model_json_schema(), indent=2, sort_keys=True))' \\
            > src/ghsci/reports/context.schema.json
    """
    committed = Path(R.__file__).with_name("context.schema.json").read_text()
    live = json.dumps(ReportContext.model_json_schema(), indent=2, sort_keys=True)
    assert live == committed.rstrip("\n"), (
        f"schema changed: bump SCHEMA_VERSION ({SCHEMA_VERSION})"
    )


@pytest.mark.parametrize("tag", sorted(DEPLOYMENT_FONTS))
def test_cjk_needs_the_deployments_fonts(tag: str) -> None:
    """Without the deployment's fonts Typst refuses the PDF rather than print
    empty boxes."""
    with pytest.raises(typst.TypstError, match="could not be displayed"):
        render(las_palmas_context(), tag)


def test_a_read_only_install_renders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service user cannot write the installed template: the compile root
    must not inherit its read-only modes."""
    import shutil
    import stat

    installed = tmp_path / "site-packages"
    shutil.copytree(Path(R.__file__).parent, installed)
    for path in [installed, *installed.rglob("*")]:
        path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    monkeypatch.setattr(R, "_package_dir", lambda *parts: installed.joinpath(*parts))
    try:
        assert render(las_palmas_context(), "en").startswith(b"%PDF-")
    finally:
        for path in [installed, *installed.rglob("*")]:
            path.chmod(path.stat().st_mode | stat.S_IWUSR)


def test_a_render_in_a_subprocess_writes_only_a_complete_pdf(tmp_path: Path) -> None:
    context = las_palmas_context()
    out = tmp_path / "report.pdf"
    R.render_in_subprocess(build_view(context, "en"), report_files(context), out)
    assert out.read_bytes() == render(context, "en")  # the same bytes as in process
    late = tmp_path / "late.pdf"
    with pytest.raises(R.RenderFailed, match="timed out"):
        R.render_in_subprocess(
            build_view(context, "en"), report_files(context), late, timeout_s=0.01
        )
    assert not late.exists() and not Path(f"{late}.partial").exists()
    broken = tmp_path / "broken.pdf"
    with pytest.raises(R.RenderFailed, match="exit"):
        R.render_in_subprocess({"timestamp": 0}, {}, broken)
    assert not broken.exists()


def test_a_report_is_named_by_what_it_is_made_of() -> None:
    context = las_palmas_context()
    view, files = build_view(context, "en"), report_files(context)
    revision = R.report_revision(view, files)
    assert len(revision) == 12 and revision == R.report_revision(
        build_view(context, "en"), files
    )
    assert R.report_revision(build_view(context, "es"), files) != revision
    assert R.report_revision(view | {"title": "other"}, files) != revision
    assert R.report_revision(view, files | {"figures/x.svg": b"<svg/>"}) != revision


def test_a_deployment_s_fonts_name_the_report_by_their_content(tmp_path: Path) -> None:
    """Fonts added or changed are a different report; the same fonts installed
    somewhere else are not."""
    context = las_palmas_context()
    view, files = build_view(context, "en"), report_files(context)
    shipped = Path(R.__file__).parent / "fonts" / "DejaVuSans.ttf"
    here, there = tmp_path / "here", tmp_path / "there"
    for directory in (here, there):
        directory.mkdir()
        (directory / "Added.ttf").write_bytes(shipped.read_bytes())
    revision = R.report_revision(view, files, font_paths=(here,))
    assert revision != R.report_revision(view, files)
    assert revision == R.report_revision(view, files, font_paths=(there,))
    (there / "Added.ttf").write_bytes(shipped.read_bytes() + b"\0")
    assert revision != R.report_revision(view, files, font_paths=(there,))


def test_the_subprocess_renders_with_the_deployment_s_fonts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The font directories reach the child process's compile."""
    used: list[tuple[Path, ...]] = []

    def recording(view: Any, **kw: Any) -> bytes:
        used.append(kw["font_paths"])
        return b"%PDF- stub"

    monkeypatch.setattr(R, "render_pdf", recording)
    view = tmp_path / "view.json"
    view.write_text(json.dumps({"timestamp": 0}), encoding="utf-8")
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    R.main([str(view), str(tmp_path / "out.pdf"), f"--font-path={fonts}"])
    assert used == [(fonts,)]

    captured: list[list[str]] = []
    monkeypatch.setattr(
        R.subprocess,
        "run",
        lambda command, **kw: (
            captured.append(command)
            or R.subprocess.CompletedProcess(command, 0, "", "")
        ),
    )
    R.render_in_subprocess(
        {"timestamp": 0}, {}, tmp_path / "x.pdf", font_paths=(fonts,)
    )
    assert f"--font-path={fonts}" in captured[0]


def test_the_green_and_heat_pages_come_before_the_back_page() -> None:
    base = las_palmas_context()
    context = base.model_copy(
        update={"maps": {**base.maps, **green_and_heat_maps()}, "about": None}
    )
    reader = pypdf.PdfReader(io.BytesIO(render(context, "en")))
    assert len(reader.pages) == 16
    assert "Vegetation cover" in reader.pages[11].extract_text()
    assert "Urban heat vulnerability" in reader.pages[14].extract_text()
    assert "Citation" in reader.pages[15].extract_text()


def test_only_the_pages_with_a_map_print() -> None:
    base = las_palmas_context()
    drawn = green_and_heat_maps()["green_cover"]
    context = base.model_copy(
        update={"maps": {**base.maps, "green_cover": drawn}, "about": None}
    )
    reader = pypdf.PdfReader(io.BytesIO(render(context, "en")))
    assert len(reader.pages) == 13
    assert "Vegetation cover" in reader.pages[11].extract_text()
    assert "Citation" in reader.pages[12].extract_text()


def test_a_report_by_areas_prints_its_areas_note() -> None:
    areas = ReportAreas(
        count=4,
        adds_up=False,
        shortfall="overlap",
        areas_population=1_200_000.0,
        region_population=1_000_000.0,
    )
    pdf = render(las_palmas_context(areas=areas), "en")
    reader = pypdf.PdfReader(io.BytesIO(pdf))
    assert len(reader.pages) == 13
    about = " ".join(reader.pages[12].extract_text().split())
    assert "reported for 4 areas" in about
    assert "the areas overlap" in about


def test_a_report_by_one_area_renders_with_the_singular_note() -> None:
    import shapely

    from ghsci.reports import figures as F

    base = las_palmas_context()
    one = [(shapely.box(1_810_000, 977_000, 1_811_000, 978_000), 30.0)]
    maps = {
        **base.maps,
        **{
            n: F.report_map(n, one, None, by_areas=True)
            for n in ("population_density", "intersection_density")
        },
    }
    areas = ReportAreas(
        count=1,
        adds_up=True,
        shortfall=None,
        areas_population=1_000_000.0,
        region_population=1_000_000.0,
    )
    context = base.model_copy(update={"maps": maps, "areas": areas})
    reader = pypdf.PdfReader(io.BytesIO(render(context, "en")))
    about = " ".join(reader.pages[-1].extract_text().split())
    assert "reported for 1 area." in about
