"""Showing or hiding a metric is presentation: it must leave every fingerprint,
and so every freshness state, alone. Switching one off changes what is computed."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.api.analysis_state import compute_fingerprints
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
def test_switching_a_metric_off_changes_only_the_indicator_fingerprint() -> None:
    base, off = _with_display({WALKABILITY: "off"})
    assert compute_fingerprints(off).indicators != compute_fingerprints(base).indicators
    assert compute_fingerprints(off).map_layers == compute_fingerprints(base).map_layers


@pytest.mark.unit
def test_old_disabled_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        IndicatorSettings.model_validate({"disabled": ["x"]})
