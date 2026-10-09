"""View model -> PDF bytes, with Typst.

The template reads only its own directory: Typst confines file access to the
compile root, so each render copies the template into a fresh temporary root
and adds that report's files (photographs, map SVGs) beside it. Only the
shipped fonts are used (``ignore_system_fonts``), the PDF's date is the given
timestamp, and nothing is fetched (the template imports no packages). The same
view therefore gives the same bytes on any machine.

    python -m ghsci.reports.render <view.json> <out.pdf> [file=path ...]

is the subprocess entry: it writes ``<out.pdf>.partial`` and renames it only
once complete, so a killed or timed-out render never leaves a finished-looking
file.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any, Literal

#: PDF/UA-1 (accessible, tagged) and PDF/A-2a (archival) in the same file.
PDF_STANDARDS: tuple[Literal["ua-1"], Literal["a-2a"]] = ("ua-1", "a-2a")


def _package_dir(*parts: str) -> Path:
    return Path(str(resources.files(__package__).joinpath(*parts)))


def render_pdf(
    view: Mapping[str, Any],
    *,
    template: str = "spatial",
    files: Mapping[str, bytes] | None = None,
    font_paths: tuple[Path, ...] = (),
) -> bytes:
    """Compile ``template`` with ``view`` into PDF bytes.

    ``files`` maps a path inside the compile root (e.g. ``"images/cover.jpg"``)
    to its bytes; the view refers to them by that path. ``font_paths`` adds
    font directories to the shipped ones (e.g. CJK fonts a deployment
    installs).
    """
    import typst

    with tempfile.TemporaryDirectory(prefix="ghsci-report-") as tmp:
        root = Path(tmp)
        shutil.copytree(_package_dir("templates", template), root, dirs_exist_ok=True)
        for relative, data in (files or {}).items():
            target = (root / relative).resolve()
            if root.resolve() not in target.parents:
                raise ValueError(
                    f"report file {relative!r} is outside the compile root"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        pdf: bytes = typst.compile(
            str(root / "report.typ"),
            root=str(root),
            font_paths=[str(_package_dir("fonts")), *map(str, font_paths)],
            ignore_system_fonts=True,
            sys_inputs={"view": json.dumps(view, ensure_ascii=False)},
            pdf_standards=list(PDF_STANDARDS),
            timestamp=int(view["timestamp"]),
        )
        return pdf


def main(argv: list[str]) -> int:
    view_path, out, *extra = argv
    files = {}
    for item in extra:
        relative, _, source = item.partition("=")
        files[relative] = Path(source).read_bytes()
    pdf = render_pdf(
        json.loads(Path(view_path).read_text(encoding="utf-8")), files=files
    )
    partial = Path(out + ".partial")
    with partial.open("wb") as handle:
        handle.write(pdf)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
