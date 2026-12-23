"""Static previews — shipped evidence of what a template describes.

A visitor decides whether to spend 45 minutes and 3 GB on a template. Words and
estimates are not enough; they should see the study region. But **anonymous
computation is forbidden**, so nothing here may be rendered on request: the
preview is generated once, checked in, and served as an immutable asset.

The build contract is the point. A preview that silently outlives the template
it depicts is worse than no preview — it is a picture of something else. So the
manifest records the exact template version and config hash it was generated
from, and :func:`preview_drift` reports a mismatch. A test asserts no template
drifts, so changing a template without regenerating its preview fails the build
rather than shipping a stale image.

**Deterministic by construction.** The renderer is pure geometry from a bundled
GeoJSON with fixed-precision rounding, so regenerating on any machine produces
a byte-identical file. That is what makes the drift check meaningful: a diff
means the template changed, never that the build ran somewhere else.

**No basemap.** The region is drawn on a plain background, so there is no tile
provider to attribute and no third-party licence to carry. Adding a basemap
later means adding attribution to the manifest and rendering it into the image.

**No indicator values.** ``headline_indicators`` stays empty until a real run
produces real numbers. Plausible-looking figures on a page a visitor uses to
decide would be worse than an empty panel.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import cache
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci.colours import STUDY_AREA

if TYPE_CHECKING:  # `ghsci.templates` imports nothing from here — no cycle.
    from ghsci.templates import ProjectTemplate

#: Where generated previews live, inside the package so they ship with it.
PREVIEW_PACKAGE = "ghsci.templates.previews"

#: Rendering contract version. Bumped when the renderer's output would change
#: for unchanged input — otherwise a re-render looks like template drift.
#: 2: transparent background and theme-neutral stroke, so the asset works on
#: both light and dark pages instead of punching a white slab through a dark
#: one.
#: 3: the app's region colour (`ghsci.colours.STUDY_AREA`) instead of
#: emerald, so the example's outline matches the project cards beside it.
RENDERER_VERSION = "3"

#: Budgets, asserted at build time and in the test. A preview is the first
#: thing a logged-out visitor downloads.
MAX_PREVIEW_BYTES = 200_000
PREVIEW_WIDTH = 640
PREVIEW_HEIGHT = 420

#: Coordinate precision in the rendered path. One decimal of an SVG user unit
#: is well under a pixel at this size, and fixing it is what makes the output
#: byte-identical across machines.
_PRECISION = 1


class PreviewManifest(BaseModel):
    """What a checked-in preview was generated from."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    template_id: str
    template_version: str
    #: The template's config hash AT GENERATION TIME. The drift check compares
    #: this against the live template — that comparison is the whole contract.
    template_config_hash: str
    code_version: str
    renderer_version: str
    #: Package locators the image was rendered from, so the inputs are named
    #: rather than implied.
    sources: tuple[str, ...]
    image: str
    alt: str = Field(min_length=1)
    width: int
    height: int
    bytes: int
    #: Empty until a real analysis run produces real numbers.
    headline_indicators: tuple[dict[str, str], ...] = ()
    #: Populated only if a basemap is ever rendered underneath the region.
    basemap_attribution: str | None = None


def _rings(geometry: dict[str, Any]) -> list[list[list[float]]]:
    """Every exterior/interior ring, whatever the geometry type."""

    kind = geometry["type"]
    if kind == "Polygon":
        return list(geometry["coordinates"])
    if kind == "MultiPolygon":
        return [ring for polygon in geometry["coordinates"] for ring in polygon]
    raise ValueError(f"unsupported preview geometry: {kind}")


def region_ring_paths(
    feature_collection: dict[str, Any],
    *,
    width: int,
    height: int,
    pad: int = 16,
) -> list[str]:
    """One SVG path per ring of the region's boundary, fitted to ``width`` x
    ``height``. Pure function of its input.

    An equirectangular fit to the bounding box, with latitude scaled by
    ``cos(mid-latitude)`` so the shape is not visibly stretched — this is a
    thumbnail, not a map product, so a full projection would be precision
    nobody looks at.
    """

    import math

    rings = [
        ring
        for feature in feature_collection["features"]
        for ring in _rings(feature["geometry"])
    ]
    xs = [point[0] for ring in rings for point in ring]
    ys = [point[1] for ring in rings for point in ring]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    lat_scale = math.cos(math.radians((min_y + max_y) / 2))
    span_x = max((max_x - min_x) * lat_scale, 1e-9)
    span_y = max(max_y - min_y, 1e-9)

    scale = min((width - 2 * pad) / span_x, (height - 2 * pad) / span_y)
    off_x = (width - span_x * scale) / 2
    off_y = (height - span_y * scale) / 2

    def project(point: Sequence[float]) -> tuple[float, float]:
        x = (point[0] - min_x) * lat_scale * scale + off_x
        # SVG y grows downward; latitude grows upward.
        y = (max_y - point[1]) * scale + off_y
        return round(x, _PRECISION), round(y, _PRECISION)

    paths = []
    for ring in rings:
        points = [project(point) for point in ring]
        # Drop consecutive duplicates left by rounding — they are invisible and
        # they inflate the file.
        deduped = [points[0]]
        for point in points[1:]:
            if point != deduped[-1]:
                deduped.append(point)
        if len(deduped) < 3:
            continue
        head = f"M{deduped[0][0]} {deduped[0][1]}"
        rest = "".join(f"L{x} {y}" for x, y in deduped[1:])
        paths.append(f"{head}{rest}Z")
    return paths


def render_region_svg(
    feature_collection: dict[str, Any],
    *,
    width: int = PREVIEW_WIDTH,
    height: int = PREVIEW_HEIGHT,
) -> str:
    """Draw the study region's boundary as a complete SVG document."""

    paths = region_ring_paths(feature_collection, width=width, height=height)
    # No background rect, and one colour that carries on both themes. A baked
    # light background is a white slab on a dark page; `currentColor` would be
    # better still, but the asset is served as an <img>, which does not inherit
    # the page's colour. The app's region colour at low alpha reads on either.
    body = "".join(
        f'<path d="{path}" fill="{STUDY_AREA}" fill-opacity="0.14" '
        f'stroke="{STUDY_AREA}" '
        'stroke-width="1.4" stroke-linejoin="round"/>'
        for path in paths
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" fill="none">'
        f"{body}</svg>\n"
    )


def manifest_path(template_id: str) -> Path:
    return Path(str(resources.files(PREVIEW_PACKAGE))) / template_id / "manifest.json"


@cache
def load_manifest(template_id: str) -> PreviewManifest | None:
    path = manifest_path(template_id)
    if not path.is_file():
        return None
    return PreviewManifest.model_validate_json(path.read_text())


@cache
def load_image(template_id: str) -> str | None:
    """The checked-in SVG. Cached: it is a packaged, immutable asset, and the
    route serving it is public — reading and decoding it from disk on every
    request is filesystem IO on the event loop for a file that cannot change
    while the process runs.

    ``build_previews`` calls :func:`forget_previews` after writing, which is
    the only thing in the tree that invalidates them.
    """

    manifest = load_manifest(template_id)
    if manifest is None:
        return None
    path = manifest_path(template_id).parent / manifest.image
    return path.read_text() if path.is_file() else None


def forget_previews() -> None:
    """Drop the cached assets — for the generator, which writes then re-reads."""

    load_manifest.cache_clear()
    load_image.cache_clear()


def preview_drift(template: ProjectTemplate) -> str | None:
    """Why this template's checked-in preview no longer depicts it, or ``None``.

    A missing preview is NOT drift: a template may ship without one, and the UI
    handles that. Drift is a preview that exists and is wrong, which is the
    failure a reader cannot detect by looking.
    """

    manifest = load_manifest(template.id)
    if manifest is None:
        return None
    if manifest.template_version != template.version:
        return (
            f"preview was generated for version {manifest.template_version}, "
            f"template is now {template.version}"
        )
    if manifest.template_config_hash != template.config_hash:
        return (
            "preview was generated from a different config "
            f"({manifest.template_config_hash[:12]}… vs {template.config_hash[:12]}…)"
        )
    if manifest.renderer_version != RENDERER_VERSION:
        return (
            f"preview was rendered by renderer {manifest.renderer_version}, "
            f"current renderer is {RENDERER_VERSION}"
        )
    return None


__all__ = [
    "MAX_PREVIEW_BYTES",
    "PREVIEW_HEIGHT",
    "PREVIEW_PACKAGE",
    "PREVIEW_WIDTH",
    "RENDERER_VERSION",
    "PreviewManifest",
    "forget_previews",
    "load_image",
    "load_manifest",
    "manifest_path",
    "preview_drift",
    "render_region_svg",
]
