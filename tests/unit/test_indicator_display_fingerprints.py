"""What only the reader sees, a metric shown or hidden and the name of a file, must
leave every fingerprint, and so every freshness state, alone."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from ghsci.api.analysis_state import compute_fingerprints
from ghsci.settings import ProjectConfig
from ghsci.settings.indicators import IndicatorSettings
from ghsci.testing.factories import make_project_config

WALKABILITY = "sp_walkability_index"


def _with_display(display: dict[str, str]):  # type: ignore[no-untyped-def]
    base = make_project_config()
    return base, base.model_copy(
        update={"indicators": IndicatorSettings.model_validate({"display": display})}
    )


@pytest.mark.unit
def test_hiding_a_metric_leaves_every_fingerprint_alone() -> None:
    base, hidden = _with_display(
        {WALKABILITY: "hidden", "all_cities_walkability": "shown"}
    )
    assert compute_fingerprints(hidden) == compute_fingerprints(base)


@pytest.mark.unit
def test_off_is_no_longer_a_choice() -> None:
    with pytest.raises(ValidationError):
        IndicatorSettings.model_validate({"display": {WALKABILITY: "off"}})


@pytest.mark.unit
def test_old_disabled_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        IndicatorSettings.model_validate({"disabled": ["x"]})


_FILE = {"path": "/uploads/f.gpkg"}
_NAMED = {"original_filename": "mine", "size_bytes": 12}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("section", "settings"),
    [
        ("region", {"kind": "file", **_FILE}),
        ("custom_areas", {**_FILE, "report_by_areas": True}),
        ("sources.population", {}),
        ("sources.osm", {}),
        ("sources.gtfs.0", {"params": {"source_path": "/uploads/f"}}),
        ("reporting.cover_image", _FILE),
        ("reporting.boundary_layers.urban", {**_FILE, "source": "S"}),
    ],
)
def test_the_name_and_size_of_a_file_leave_every_fingerprint_alone(
    section: str, settings: dict[str, Any]
) -> None:
    def fingerprints(file: dict[str, Any]) -> Any:
        dumped = make_project_config().model_dump(mode="json", by_alias=True)
        if section == "sources.gtfs.0":
            dumped["sources"]["gtfs"] = [
                dict(dumped["sources"]["osm"], loader="gtfs_loader")
            ]
        *parents, last = section.split(".")
        node: Any = dumped
        for key in parents:
            node = node[int(key)] if key.isdigit() else node[key]
        key = int(last) if last.isdigit() else last
        kept = node[key] if section.startswith("sources.") else {}
        node[key] = {**kept, **file}
        config = ProjectConfig.model_validate(dumped)
        return config, compute_fingerprints(config)

    plain, before = fingerprints(settings)
    named, after = fingerprints({**settings, **_NAMED})
    assert named != plain
    assert after == before
