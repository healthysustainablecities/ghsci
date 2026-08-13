"""Tier 1 — the static preview build contract.

A stale preview is the failure a reader cannot detect by looking: it is a
picture of a template that no longer exists, and it looks exactly like a fresh
one. The drift gate below is what makes that impossible to ship.
"""

from __future__ import annotations

import json
from importlib import resources

import pytest

from ghsci.templates import PROJECT_TEMPLATES
from ghsci.templates.build_preview import PREVIEW_ALT, PREVIEW_SOURCES, check
from ghsci.templates.preview import (
    MAX_PREVIEW_BYTES,
    PREVIEW_HEIGHT,
    PREVIEW_WIDTH,
    load_image,
    load_manifest,
    preview_drift,
    render_region_svg,
)

pytestmark = pytest.mark.unit

_TEMPLATE = PROJECT_TEMPLATES[0]


def _region() -> dict[str, object]:
    source = PREVIEW_SOURCES[_TEMPLATE.id]
    return json.loads(
        (resources.files("ghsci.loaders.data") / source).read_text(encoding="utf-8")
    )


def test_no_template_ships_a_preview_of_something_else() -> None:
    """THE build contract.

    Change a template's config without regenerating its preview and this fails,
    naming what moved. Regenerate with
    ``python -m ghsci.templates.build_preview``.
    """

    drifted = {
        template.id: reason
        for template in PROJECT_TEMPLATES
        if (reason := preview_drift(template)) is not None
    }
    assert not drifted, f"stale previews: {drifted}"


def test_the_check_command_agrees() -> None:
    """The CI entry point and the test assert the same thing, so a green suite
    cannot coexist with a red gate."""

    assert check() == 0


def test_the_shipped_preview_is_within_its_budgets() -> None:
    manifest = load_manifest(_TEMPLATE.id)
    image = load_image(_TEMPLATE.id)

    assert manifest is not None and image is not None
    encoded = image.encode("utf-8")
    assert len(encoded) <= MAX_PREVIEW_BYTES
    assert manifest.bytes == len(encoded), "the manifest's size claim is checkable"
    assert (manifest.width, manifest.height) == (PREVIEW_WIDTH, PREVIEW_HEIGHT)
    assert f'viewBox="0 0 {PREVIEW_WIDTH} {PREVIEW_HEIGHT}"' in image


def test_every_preview_carries_alt_text() -> None:
    """The preview is the main content of the landing page. A screen-reader
    user gets the alt text and nothing else."""

    for template in PROJECT_TEMPLATES:
        manifest = load_manifest(template.id)
        if manifest is None:
            continue
        assert manifest.alt.strip()
        assert manifest.alt == PREVIEW_ALT[template.id]


def test_rendering_is_deterministic() -> None:
    """Byte-identical on re-render, which is what makes drift meaningful: a
    diff means the template changed, never that the build ran elsewhere."""

    region = _region()

    assert render_region_svg(region) == render_region_svg(region)
    assert render_region_svg(region) == load_image(_TEMPLATE.id)


def test_the_image_is_inert_and_self_contained() -> None:
    """It is served to anonymous visitors from the API origin."""

    image = load_image(_TEMPLATE.id) or ""
    # The SVG namespace declaration is a required identifier, not a fetch —
    # nothing resolves it. Everything else claiming a URL would be a network
    # reference in an asset that must be self-contained.
    without_namespace = image.replace('xmlns="http://www.w3.org/2000/svg"', "")

    for forbidden in ("<script", "<foreignObject", "<image", "xlink:href", "url("):
        assert forbidden not in image, f"preview contains {forbidden!r}"
    for scheme in ("http://", "https://", "data:"):
        assert scheme not in without_namespace, f"preview references {scheme!r}"


def test_no_absolute_build_paths_leak_into_the_manifest() -> None:
    """A manifest naming the build machine's filesystem is a leak, and makes
    the artifact non-reproducible."""

    manifest = load_manifest(_TEMPLATE.id)
    assert manifest is not None
    serialized = json.dumps(manifest.model_dump(mode="json"))

    assert "/Users/" not in serialized
    assert "/home/" not in serialized
    for source in manifest.sources:
        assert source.startswith("package://ghsci.loaders.data/")


def test_headline_indicators_are_empty_until_a_real_run_produces_them() -> None:
    """Deliberate. Plausible-looking numbers on the page a visitor decides from
    would be worse than an empty panel."""

    manifest = load_manifest(_TEMPLATE.id)
    assert manifest is not None
    assert manifest.headline_indicators == ()


def test_a_basemap_would_have_to_declare_its_attribution() -> None:
    """No basemap today, hence no tile provider to attribute. The field exists
    so adding one cannot skip the licence."""

    manifest = load_manifest(_TEMPLATE.id)
    assert manifest is not None
    assert manifest.basemap_attribution is None


def test_drift_is_reported_when_the_template_moves() -> None:
    """The gate has to actually fire — a check that only ever passes is not a
    check."""

    moved = _TEMPLATE.model_copy(update={"version": "99"})

    reason = preview_drift(moved)

    assert reason is not None
    assert "version" in reason


def test_a_template_with_no_preview_is_not_drift() -> None:
    """A template may ship without one; the UI handles a missing preview. Drift
    is a preview that EXISTS and is wrong."""

    unknown = _TEMPLATE.model_copy(update={"id": "no-such-template"})

    assert preview_drift(unknown) is None
