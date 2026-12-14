"""Tier 2 — loader specification <-> code parity.

Every builtin loader has a specification document under
``docs/architecture/specs/loaders/<integration_role>.md`` (see
``docs/architecture/specs/README.md``). Each spec carries a YAML
front-matter block of machine-checkable facts. This test asserts that
those facts never drift from the code: the front matter must equal the
values derived from the loader's ``@source_loader`` decorator
(``__loader_spec__``), its ``parameters_model``, and its
``expectation_set``.

If a loader's role / upstreams / produced types / parameters /
expectations change and its spec file does not (or vice versa), this
test fails — which is the point.

The loader registry only auto-registers a loader when its module is
imported, and ``ghsci.loaders.builtins.__init__`` imports only three of
them (the rest self-register lazily inside the resolver). So this
test imports every class explicitly and reads ``__loader_spec__``
straight off each class — it does not depend on registry population
order.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from ghsci.loaders.builtins.custom_areas import CustomAreasLoader
from ghsci.loaders.builtins.greenness import GreennessLoader
from ghsci.loaders.builtins.gtfs import GtfsLoader
from ghsci.loaders.builtins.heat_season import HeatSeasonLoader
from ghsci.loaders.builtins.hot_season import (
    LandsatHotSeasonLoader,
    S2HotSeasonLoader,
)
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.builtins.network import NetworkLoader
from ghsci.loaders.builtins.open_space import OpenSpaceLoader
from ghsci.loaders.builtins.osm import OsmLoader
from ghsci.loaders.builtins.poi import PoiLoader
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.builtins.sample_point import SamplePointLoader
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader

# Every builtin loader. Imported explicitly so the test never depends on
# registry population order (see module docstring). The accessibility
# computation is no longer a loader — it runs as scalar ``direct`` indicators
# (``indicators/builtins/accessibility.py``), so it has no loader spec.
BUILTIN_LOADERS: list[type] = [
    RegionLoader,
    RasterGridLoader,
    NetworkLoader,
    OsmLoader,
    GtfsLoader,
    OpenSpaceLoader,
    PoiLoader,
    SamplePointLoader,
    NdviYearLoader,
    GreennessLoader,
    CustomAreasLoader,
    LandsatHotSeasonLoader,
    S2HotSeasonLoader,
    HeatSeasonLoader,
    UrbanHeatLoader,
]

SPEC_DIR = Path(__file__).resolve().parents[2] / "docs/architecture/specs/loaders"

# Front-matter keys compared as ordered lists (order is significant).
_ORDERED_KEYS = frozenset({"transformation_steps"})


def _front_matter(md_path: Path) -> dict[str, Any]:
    """Parse the leading ``--- ... ---`` YAML front-matter block."""
    text = md_path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise AssertionError(f"{md_path.name}: missing YAML front matter")
    # The block is everything between the first and second '---' fence.
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise AssertionError(f"{md_path.name}: unterminated front matter")
    parsed = yaml.safe_load(parts[1])
    if not isinstance(parsed, dict):
        raise AssertionError(f"{md_path.name}: front matter is not a mapping")
    return parsed


def _code_facts(loader_cls: type) -> dict[str, Any]:
    """Derive the machine-checkable facts from the loader class."""
    spec = loader_cls.__loader_spec__  # type: ignore[attr-defined]
    params_model = spec.parameters_model
    expectation_set = spec.expectation_set
    return {
        "loader_class": loader_cls.__name__,
        "module": loader_cls.__module__,
        "integration_role": spec.integration_role,
        "provider": spec.provider,
        "standardized_contract": spec.standardized_contract,
        "transformation_steps": list(spec.transformation_steps),
        "upstream_loaders": sorted(spec.upstream_loaders),
        "optional_upstream_loaders": sorted(spec.optional_upstream_loaders),
        "produces_feature_types": sorted(spec.produces_feature_types),
        "produces_relationship_kinds": sorted(spec.produces_relationship_kinds),
        "produces_observation_keys": sorted(spec.produces_observation_keys),
        "parameters_model": (
            params_model.__name__ if params_model is not None else None
        ),
        "parameters_fields": (
            sorted(params_model.model_fields) if params_model is not None else []
        ),
        "expectation_set": (
            expectation_set.__name__ if expectation_set is not None else None
        ),
        "expectation_fields": (
            sorted(expectation_set.model_fields) if expectation_set is not None else []
        ),
    }


def _normalise(key: str, value: Any) -> Any:
    """Sort list values for set-compared keys; leave ordered keys as-is."""
    if isinstance(value, list) and key not in _ORDERED_KEYS:
        return sorted(value)
    return value


@pytest.mark.unit
@pytest.mark.parametrize(
    "loader_cls",
    BUILTIN_LOADERS,
    ids=[c.__loader_spec__.integration_role for c in BUILTIN_LOADERS],  # type: ignore[attr-defined]
)
def test_loader_spec_parity(loader_cls: type) -> None:
    """Each loader's spec front matter matches its code facts."""
    code = _code_facts(loader_cls)
    role = code["integration_role"]
    md_path = SPEC_DIR / f"{role}.md"
    assert md_path.is_file(), (
        f"missing loader spec: {md_path} — every builtin loader needs a "
        "specification file (see docs/architecture/specs/README.md)"
    )

    declared = _front_matter(md_path)
    for key, code_value in code.items():
        assert key in declared, f"{role}.md front matter is missing the '{key}' key"
        assert _normalise(key, declared[key]) == _normalise(key, code_value), (
            f"{role}.md front-matter '{key}' has drifted from the code:\n"
            f"  spec: {declared[key]!r}\n"
            f"  code: {code_value!r}"
        )


@pytest.mark.unit
def test_every_spec_file_maps_to_a_loader() -> None:
    """No orphan / misnamed spec files: the set of *.md files equals the
    set of builtin loader integration roles."""
    roles = {
        c.__loader_spec__.integration_role  # type: ignore[attr-defined]
        for c in BUILTIN_LOADERS
    }
    spec_files = {p.stem for p in SPEC_DIR.glob("*.md")}
    assert spec_files == roles, (
        "loader spec files are out of sync with the builtin loaders:\n"
        f"  spec files without a loader: {sorted(spec_files - roles)}\n"
        f"  loaders without a spec file: {sorted(roles - spec_files)}"
    )
