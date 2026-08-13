"""Regenerate a template's checked-in static preview.

    python -m ghsci.templates.build_preview            # every template
    python -m ghsci.templates.build_preview las-palmas # one
    python -m ghsci.templates.build_preview --check    # CI: is anything stale?

The output is committed. It is generated rather than hand-drawn so it cannot
drift from the template silently, and it is *checked in* rather than rendered
on request because anonymous computation is forbidden — a logged-out visitor
must be able to see the region without the server doing work for them.

``--check`` is the build contract: it fails when a template's config or version
has moved past the preview shipped alongside it. That is the failure a reader
cannot detect by looking, because a stale preview looks exactly like a fresh
one.
"""

from __future__ import annotations

import argparse
import json
import sys
from importlib import resources
from pathlib import Path

from ghsci.bundled_data import LAS_PALMAS_REGION_GEOJSON
from ghsci.code_version import code_version
from ghsci.templates import PROJECT_TEMPLATES, ProjectTemplate, get_template
from ghsci.templates.preview import (
    MAX_PREVIEW_BYTES,
    PREVIEW_HEIGHT,
    PREVIEW_WIDTH,
    RENDERER_VERSION,
    PreviewManifest,
    forget_previews,
    manifest_path,
    preview_drift,
    render_region_svg,
)

#: What each template's preview is drawn from. A template with no entry ships
#: no preview — deliberately explicit, so adding a template does not silently
#: produce a picture of the wrong place.
PREVIEW_SOURCES: dict[str, str] = {"las-palmas": LAS_PALMAS_REGION_GEOJSON}

#: Alt text is required, not generated: the preview is the main content of the
#: landing page, and a screen-reader user gets nothing else.
PREVIEW_ALT: dict[str, str] = {
    "las-palmas": (
        "Outline map of the Las Palmas de Gran Canaria urban study region, "
        "the area this template analyses."
    )
}

EXIT_OK = 0
EXIT_STALE = 1


def build(template: ProjectTemplate) -> Path:
    """Render and write one preview + its manifest. Returns the manifest path."""

    source = PREVIEW_SOURCES[template.id]
    geojson = json.loads(
        (resources.files("ghsci.loaders.data") / source).read_text(encoding="utf-8")
    )
    svg = render_region_svg(geojson, width=PREVIEW_WIDTH, height=PREVIEW_HEIGHT)
    encoded = svg.encode("utf-8")
    if len(encoded) > MAX_PREVIEW_BYTES:
        raise SystemExit(
            f"{template.id}: preview is {len(encoded)} bytes, over the "
            f"{MAX_PREVIEW_BYTES} budget"
        )

    target = manifest_path(template.id)
    target.parent.mkdir(parents=True, exist_ok=True)
    (target.parent / "region.svg").write_text(svg, encoding="utf-8")
    manifest = PreviewManifest(
        template_id=template.id,
        template_version=template.version,
        template_config_hash=template.config_hash,
        code_version=code_version(),
        renderer_version=RENDERER_VERSION,
        sources=(f"package://ghsci.loaders.data/{source}",),
        image="region.svg",
        alt=PREVIEW_ALT[template.id],
        width=PREVIEW_WIDTH,
        height=PREVIEW_HEIGHT,
        bytes=len(encoded),
    )
    target.write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    # The loaders cache: packaged assets do not change under a running API, but
    # they do change under this. `--check` in the same process must read what
    # was just written, not what was there when it started.
    forget_previews()
    return target


def check() -> int:
    stale = [
        f"{template.id}: {reason}"
        for template in PROJECT_TEMPLATES
        if (reason := preview_drift(template)) is not None
    ]
    if not stale:
        print("every template's preview matches the template it depicts")
        return EXIT_OK
    for line in stale:
        print(line, file=sys.stderr)
    print(
        "\nregenerate with: python -m ghsci.templates.build_preview",
        file=sys.stderr,
    )
    return EXIT_STALE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.templates.build_preview", description=__doc__
    )
    parser.add_argument("template_id", nargs="?", help="default: every template")
    parser.add_argument(
        "--check",
        action="store_true",
        help="report stale previews and exit non-zero; write nothing",
    )
    args = parser.parse_args(argv)
    if args.check:
        return check()

    if args.template_id:
        template = get_template(args.template_id)
        if template is None:
            parser.error(f"no template {args.template_id!r}")
        targets = [template]
    else:
        targets = [t for t in PROJECT_TEMPLATES if t.id in PREVIEW_SOURCES]

    for template in targets:
        if template.id not in PREVIEW_SOURCES:
            print(f"{template.id}: no preview source registered; skipped")
            continue
        print(f"{template.id}: wrote {build(template)}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
