"""Tier 2 — what the API credits a project's published figures with: the
registry over the current data generation and the settings it was computed with
(``ghsci.api.attribution``), and the ``Link`` header a CSV download carries."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import pytest

from ghsci.api.attribution import credit_links, published_credits
from ghsci.catalog.attribution import Credit, project_credits
from ghsci.settings.examples import las_palmas_template
from ghsci.storage.errors import NotFoundError

pytestmark = pytest.mark.unit


def _request(*, published: bool, snapshot_exists: bool = True) -> Any:
    generation, workflow_id, snapshot_id = str(uuid4()), str(uuid4()), str(uuid4())
    output = SimpleNamespace(phase_run_id=generation)
    plane = SimpleNamespace(
        phase_output=SimpleNamespace(
            get_current=lambda project, scenario, kind: (
                SimpleNamespace(current_output_id="out") if published else None
            ),
            get_output=lambda output_id: output,
        ),
        workflow=SimpleNamespace(
            get_phase=lambda phase_id: SimpleNamespace(workflow_run_id=workflow_id),
            get_workflow=lambda run_id: SimpleNamespace(config_snapshot_id=snapshot_id),
        ),
    )

    def get_snapshot(snapshot: Any) -> Any:
        if not snapshot_exists:
            raise NotFoundError("gone")
        return SimpleNamespace(config_json=las_palmas_template().model_dump_json())

    backend = SimpleNamespace(project_config=SimpleNamespace(get_snapshot=get_snapshot))
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(control_plane=plane, backend=backend))
    )


def _project_backend() -> Any:
    rows = [
        SimpleNamespace(integration_role=role, slot_name=role, id=uuid4())
        for role in ("osm", "gtfs")
    ]
    return SimpleNamespace(
        source_catalog=SimpleNamespace(list=lambda: rows),
        ingestion_run=SimpleNamespace(
            list_by_phase_run=lambda phase: [],
            list_by_source=lambda source, status: [],
        ),
    )


def test_the_published_generations_settings_name_its_timetables() -> None:
    credits = published_credits(_request(published=True), uuid4(), _project_backend())
    assert [c.role for c in credits] == ["osm", "gtfs"]
    guaguas = las_palmas_template().sources.gtfs[0]
    assert guaguas.metadata is not None
    assert credits[1].name == guaguas.metadata.title


@pytest.mark.parametrize(
    "request_",
    [_request(published=False), _request(published=True, snapshot_exists=False)],
)
def test_before_a_generation_is_published_no_timetable_is_named(request_: Any) -> None:
    credits = published_credits(request_, uuid4(), _project_backend())
    assert [c.role for c in credits] == ["osm"]


def test_a_csv_names_each_licence_and_the_full_credits() -> None:
    osm, feed = project_credits(
        [
            SimpleNamespace(integration_role=r, slot_name=r, id=uuid4())
            for r in ("osm", "gtfs")
        ],  # type: ignore[misc]
        gtfs=[las_palmas_template().sources.gtfs[0].metadata],  # type: ignore[list-item]
    )
    unstated = Credit(
        role="gtfs",
        name="Buses",
        attribution="Buses",
        licence="licence not stated",
        licence_stated=False,
    )
    project = uuid4()
    links = credit_links([osm, feed, unstated], project).split(", <")
    assert len(links) == 2  # a licence with no address has no link of its own
    licence, title = links[0].split("; title*=UTF-8''")
    assert licence == '<https://opendatacommons.org/licenses/odbl/1-0/>; rel="license"'
    assert unquote(title) == "© OpenStreetMap contributors (ODbL-1.0)"
    assert links[1] == (
        f'/api/v1/projects/{project}/attribution>; rel="describedby"; '
        'type="application/json"'
    )
    links[0].encode("latin-1")  # a header value must be
