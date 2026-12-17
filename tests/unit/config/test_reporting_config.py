"""Tier 2 — ``ProjectConfig.reporting``: the project's report settings."""

from __future__ import annotations

from typing import Any, cast

import pytest
from pydantic import ValidationError

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.settings.examples import las_palmas_template
from ghsci.settings.reporting import ReportingConfig, ReportLanguage
from ghsci.testing import make_project_config
from ghsci.uploads import iter_config_paths

pytestmark = pytest.mark.unit


def test_only_shipped_languages_are_accepted() -> None:
    ReportingConfig(languages={"es-419": ReportLanguage(), "fa": ReportLanguage()})
    with pytest.raises(ValidationError, match="not available in \\['xx'\\]"):
        ReportingConfig(languages={"xx": ReportLanguage()})


def test_editing_the_report_makes_only_the_report_stale() -> None:
    """Fingerprints decide whether each phase is current; the report text is
    part of the report's alone."""
    service = AnalysisStateService(cast(Any, None), cast(Any, None))
    base = make_project_config()
    edited = base.model_copy(
        update={
            "reporting": ReportingConfig(
                languages={"en": ReportLanguage(summary_spatial="New summary.")},
                publication_ready=True,
            )
        }
    )
    before, after = (service.compute_fingerprints(c) for c in (base, edited))
    assert (before.map_layers, before.indicators) == (
        after.map_layers,
        after.indicators,
    )
    assert before.reports != after.reports


def test_uploaded_report_files_are_tracked_as_config_paths() -> None:
    """Ownership transfer and the uploads cutover move every file a config names."""
    reporting = las_palmas_template().reporting
    assert reporting.example is True
    assert set(reporting.languages) == {"en", "es", "ca"}
    paths = {
        value for _, _, value in iter_config_paths(reporting.model_dump(mode="json"))
    }
    assert len(paths) == 4  # the two boundary layers and the two photographs
