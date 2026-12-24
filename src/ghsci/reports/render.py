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

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any, Literal

from ghsci._hashing import tagged_digest

#: The render subprocess's limits. Measured on the deployment box: a 12-page
#: report renders in 0.4 s with 83 MB resident and 1.25 GB of address space
#: (Typst's thread pools reserve far more than they touch), hence a generous cap
#: that still stops a runaway.
RENDER_TIMEOUT_S = 60
_FONT_PATH = "--font-path="  # the subprocess's argument naming a font directory
RENDER_ADDRESS_SPACE = 4 * 1024**3


class RenderFailed(RuntimeError):
    """The render subprocess failed, ran out of time or of memory."""


#: PDF/UA-1 (accessible, tagged) and PDF/A-2a (archival) in the same file.
PDF_STANDARDS: tuple[Literal["ua-1"], Literal["a-2a"]] = ("ua-1", "a-2a")


def _package_dir(*parts: str) -> Path:
    return Path(str(resources.files(__package__).joinpath(*parts)))


def _copy_contents(source: Path, target: Path) -> None:
    """Copy a directory's files, not their permissions: an installed package is
    read-only to the service user, and the report's own files are written into
    the copy (``shutil.copytree`` would carry the read-only modes over)."""
    for path in sorted(source.rglob("*")):
        if path.is_file():
            destination = target / path.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(path.read_bytes())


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
        _copy_contents(_package_dir("templates", template), root)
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


def report_revision(
    view: Mapping[str, Any],
    files: Mapping[str, bytes],
    *,
    template: str = "spatial",
    font_paths: Sequence[Path] = (),
) -> str:
    """Twelve hex characters naming a rendered PDF by everything it is made of:
    the view (the context in one language), the report's files, the shipped
    template and fonts, the fonts a deployment adds (``font_paths``), and the
    Typst version. An unchanged report keeps its name, so it is not rendered
    again."""
    from importlib.metadata import version

    shipped = {
        f"{base.name}/{path.relative_to(base)}": hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for base in (_package_dir("templates", template), _package_dir("fonts"))
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }
    supplied = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    # by content, not location: the same fonts installed elsewhere name the same PDF
    added = sorted(
        hashlib.sha256(path.read_bytes()).hexdigest()
        for base in font_paths
        for path in Path(base).rglob("*")
        if path.is_file()
    )
    return tagged_digest(
        "report",
        dict(view),
        supplied,
        shipped,
        *([added] if added else []),
        version("typst"),
    )[:12]


def render_in_subprocess(
    view: Mapping[str, Any],
    files: Mapping[str, bytes],
    out: Path,
    *,
    font_paths: Sequence[Path] = (),
    timeout_s: float = RENDER_TIMEOUT_S,
) -> None:
    """Render ``view`` to ``out`` in a child process (``python -m
    ghsci.reports.render``): killed after ``timeout_s``, its address space
    capped, and ``out`` present only if it completed. ``font_paths`` as for
    :func:`render_pdf`."""
    partial = Path(f"{out}.partial")
    with tempfile.TemporaryDirectory(prefix="ghsci-report-input-") as tmp:
        root = Path(tmp)
        (root / "view.json").write_text(json.dumps(view, ensure_ascii=False), "utf-8")
        args = [f"{_FONT_PATH}{path}" for path in font_paths]
        for number, (relative, data) in enumerate(sorted(files.items())):
            source = root / f"file-{number}"
            source.write_bytes(data)
            args.append(f"{relative}={source}")
        command = [
            sys.executable,
            "-m",
            "ghsci.reports.render",
            str(root / "view.json"),
            str(out),
        ]
        try:
            completed = subprocess.run(  # noqa: S603 - our own module, our arguments
                [*command, *args],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            partial.unlink(missing_ok=True)
            raise RenderFailed(
                f"report render timed out after {timeout_s} s"
            ) from error
    if completed.returncode != 0:
        partial.unlink(missing_ok=True)
        raise RenderFailed(
            f"report render failed (exit {completed.returncode}): {completed.stderr[-2_000:]}"
        )


def _limit_address_space() -> None:
    try:
        import resource

        resource.setrlimit(
            resource.RLIMIT_AS, (RENDER_ADDRESS_SPACE, RENDER_ADDRESS_SPACE)
        )
    except (ImportError, ValueError, OSError):  # not on this platform (macOS refuses)
        pass


def main(argv: list[str]) -> int:
    view_path, out, *extra = argv
    files = {}
    font_paths = []
    for item in extra:
        if item.startswith(_FONT_PATH):
            font_paths.append(Path(item.removeprefix(_FONT_PATH)))
            continue
        relative, _, source = item.partition("=")
        files[relative] = Path(source).read_bytes()
    pdf = render_pdf(
        json.loads(Path(view_path).read_text(encoding="utf-8")),
        files=files,
        font_paths=tuple(font_paths),
    )
    partial = Path(out + ".partial")
    with partial.open("wb") as handle:
        handle.write(pdf)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(partial, out)
    return 0


if __name__ == "__main__":
    # the subprocess only: capping the caller's own process (a test calling
    # main, a worker) would starve everything else it does
    _limit_address_space()
    import typst

    try:
        sys.exit(main(sys.argv[1:]))
    except typst.TypstError as error:
        # what Typst refused, as it says it: the caller prints this, not a traceback
        sys.exit(str(error))
