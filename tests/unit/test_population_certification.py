"""Tier 2 — the dataset a population run read, for every grid method, and only when the
file was PROVEN to be it (a census raster read by a fishnet is not cited as GHS-POP)."""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.loaders.builtins._population_dataset_registry import (
    population_certification,
)


def test_the_citation_is_the_dataset_the_run_read_whatever_the_grid_method() -> None:
    unadj = population_certification(
        {
            "population_source": {
                "dataset_id": "worldpop_unadj_2000_2020",
                "certified": True,
            }
        }
    )
    assert unadj["release"] == "2000-2020"
    assert "UN-adjusted" in unadj["title"]

    canonical = {
        "allocation_manifest": {"certification": {"title": "From the manifest"}}
    }
    assert population_certification(canonical) == {"title": "From the manifest"}


def test_a_dataset_the_file_was_not_proven_to_be_is_not_cited() -> None:
    """The UI uploads under the GHS-POP preset whatever the file is, and only the
    Standard grid checks it: a census raster read by a fishnet was cited as GHS-POP."""
    unproven = {
        "population_source": {"dataset_id": "ghs_pop_2023a", "certified": False}
    }
    assert population_certification(unproven) == {}
    assert (
        population_certification({"population_source": {"dataset_id": "ghs_pop_2023a"}})
        == {}
    )
    proven = {"population_source": {"dataset_id": "ghs_pop_2023a", "certified": True}}
    assert "GHS-POP" in population_certification(proven)["title"]


@pytest.mark.parametrize(
    "details",
    [
        {},
        {"population_source": {}},
        {"population_source": {"dataset_id": "no-such", "certified": True}},
    ],
)
def test_a_run_that_names_no_known_dataset_has_no_certification(
    details: dict[str, Any],
) -> None:
    assert population_certification(details) == {}
