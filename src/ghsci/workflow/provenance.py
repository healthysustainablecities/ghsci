"""What a published phase was made from, kept with its publication.

A project's pins, its ingestion runs and its result sets all describe *now*: an
update check overwrites a pin, a later phase takes over a reused ingestion run,
and publishing prunes the results before it. So the answer to "which data made
these figures" is copied once, as the phase is published, into the phase output's
artifact manifest (``phase_outputs.artifact_manifest_json``), which nothing
rewrites or prunes. It outlives the results it describes.

Data preparation records its inputs. Indicator computation records its result
sets and names the data preparation they were computed from, by output id and by
the digest of that record, so a report leads to its inputs in two steps.

``PROVENANCE_VERSION`` names the shape: a reader years later must know which it is
reading. Add fields freely; raise it when one changes meaning or goes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import shapely

from ghsci._code_identity import software_versions, tippecanoe_version
from ghsci._hashing import canonical_digest, sha256_file
from ghsci.loaders.builtins.region import analysis_region
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin
from ghsci.storage.interfaces.indicator_result import IndicatorResultSetRow
from ghsci.storage.interfaces.ingestion_run import IngestionRunRow, settled_at
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRepository,
    PhaseOutputRow,
    PhaseRunRow,
)

PROVENANCE_VERSION = 1

#: The project's pins of one loader role (``CacheCatalogRepository.list_project_sources``).
PinsFor = Callable[[str], Sequence[ProjectSourcePin]]

#: The one source slot not named after its loader's role, which pins go by.
_ROLE_OF_SLOT = {"population": "raster_grid"}

#: Longer text is recorded as its hash. Four loaders are each handed the study area
#: as text: 450 KB of one city's 505 KB record, in a column every status poll reads.
_LONGEST_TEXT = 2000


def _short(value: Any) -> Any:
    """``value`` with every long text in it replaced by its hash and length."""
    if isinstance(value, dict):
        return {key: _short(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_short(item) for item in value]
    if isinstance(value, str) and len(value) > _LONGEST_TEXT:
        return {
            "sha256": hashlib.sha256(value.encode()).hexdigest(),
            "length": len(value),
        }
    return value


def _boundary(project_backend: Any, *, geocoded: bool) -> dict[str, Any] | None:
    """The study area that was used, by the hash of its shape.

    A boundary found by place name is kept whole: the geocoder may draw it
    differently next time, and nothing else holds it. A file, a drawn shape or
    typed bounds are in the uploads or in the settings snapshot."""
    region = analysis_region(
        project_backend.feature.list_current_features(feature_type_slug="region")
    )
    if region is None:
        return None
    # Through shapely, so both editions' encodings of one shape hash alike.
    wkb = shapely.to_wkb(shapely.from_wkb(bytes.fromhex(region.geometry_wkb_hex)))
    return {
        "sha256": hashlib.sha256(wkb).hexdigest(),
        "attributes": region.attributes_json,
        **({"wkb_hex": wkb.hex()} if geocoded else {}),
    }


def _texts(value: Any) -> set[str]:
    """Every text in ``value``, at any depth."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return set().union(*map(_texts, value))
    return {value} if isinstance(value, str) else set()


def _files(run: IngestionRunRow, assets: Iterable[Any]) -> list[dict[str, Any]]:
    """The files ``run`` read. A file is registered once, by the first run that read
    its path, so one another run registered is found by its path in ``run``'s
    parameters and hashed again: other bytes may be there now."""
    named = _texts(run.parameters_json)
    found = []
    for asset in assets:
        sha256, size = asset.sha256, asset.size_bytes
        if asset.ingestion_run_id != run.id:
            if asset.storage_uri not in named:
                continue
            path = Path(asset.storage_uri)
            if path.is_file():
                sha256, size = sha256_file(path), path.stat().st_size
        found.append(
            {
                "name": asset.metadata_json.get("original_name")
                or asset.storage_uri.rsplit("/", 1)[-1],
                "format": asset.format,
                "sha256": sha256,
                "size_bytes": size,
                "recorded_at": asset.created_at.isoformat(),
            }
        )
    return found


def _carried_over(
    project_backend: Any, sources: Iterable[Any], roles: Collection[str]
) -> list[IngestionRunRow]:
    """The run each of ``roles`` last succeeded with, whichever source it was of."""
    latest: dict[str, IngestionRunRow] = {}
    for source in sources:
        role = _ROLE_OF_SLOT.get(source.slot_name, source.slot_name)
        if role not in roles:
            continue
        for run in project_backend.ingestion_run.list_by_source(
            source.id, status="succeeded"
        ):
            if role not in latest or settled_at(run) > settled_at(latest[role]):
                latest[role] = run
    return list(latest.values())


def data_preparation_provenance(
    project_backend: Any,
    *,
    phase: PhaseRunRow,
    pins_for: PinsFor,
    unfinished: Collection[str] = (),
    earlier: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Every input behind the data ``phase`` left: those it made or reused, and the
    layers of its ``unfinished`` roles (optional loaders that failed or were
    skipped), which an earlier run stored and indicators still read. The latter are
    marked ``carried_over``.

    Read as the phase is published, before another run can start: only then are
    the project's pins the sources this phase read. What only an earlier phase
    could know is taken from ``earlier``, the record published before this one,
    and is ``None`` where that has none: the sources of a layer carried over, and
    the software a reused run was made with."""
    sources = {row.id: row for row in project_backend.source_catalog.list()}
    assets = project_backend.file_asset.list_assets(zone="raw")
    earlier = earlier or {"inputs": [], "software": {}}
    recorded = {entry["ingestion_run_id"]: entry for entry in earlier["inputs"]}
    # osmium-tool cuts the city out of the extract and is not a library; its banner
    # reads as tippecanoe's does.
    current = {**software_versions(), "osmium-tool": tippecanoe_version("osmium")}
    current_key = canonical_digest(current)
    software: dict[str, Any] = {}
    done = [
        run
        for run in project_backend.ingestion_run.list_by_phase_run(
            RunId(UUID(phase.id))
        )
        if run.status == "succeeded"
    ]
    carried = _carried_over(project_backend, sources.values(), unfinished)
    inputs = []
    for run, carried_over in [
        *((run, False) for run in done),
        *((run, True) for run in carried if run not in done),
    ]:
        known = recorded.get(str(run.id))
        if settled_at(run) >= phase.created_at:
            made_with: str | None = current_key
            software[current_key] = current
        else:
            made_with = known["software"] if known else None
            if made_with is not None:
                software[made_with] = earlier["software"][made_with]
        if carried_over and known:
            inputs.append({**known, "carried_over": True})
            continue
        source = sources[run.source_id]
        manifest = project_backend.loader_manifest.get_manifest(str(run.id))
        # The loader's role, not the source row's ``integration_role``, which reads
        # "population" for the grid loader and "custom" for a dozen others.
        role = (
            manifest.integration_role
            if manifest is not None
            else _ROLE_OF_SLOT.get(source.slot_name, source.slot_name)
        )
        inputs.append(
            {
                "role": role,
                "slot": source.slot_name,
                "carried_over": carried_over,
                "dataset": source.model_dump(
                    mode="json",
                    include={
                        "title",
                        "provider",
                        "citations_json",
                        "attribution",
                        "license",
                        "source_url",
                    },
                ),
                "ingestion_run_id": str(run.id),
                "started_at": run.started_at.isoformat(),
                "completed_at": run.completed_at.isoformat()
                if run.completed_at
                else None,
                "code_version": run.code_version,
                "software": made_with,
                "config_snapshot_id": str(run.config_snapshot_id),
                "source_content_sha256": run.source_content_sha256,
                "parameters": _short(run.parameters_json),
                "details": _short(run.details_json),
                # What each upstream source resolved to: its address, release,
                # scene ids and content hash, as the pin that a rerun reads. The pins
                # may have moved past a layer carried over, so they are not its.
                "sources": None
                if carried_over
                else {
                    pin.source_part: (
                        json.loads(pin.resolved_json)
                        if pin.resolved_json is not None
                        else {
                            "provider": pin.provider,
                            "identity_sha256": pin.identity_sha256,
                            "content_sha256": pin.content_sha256,
                        }
                    )
                    for pin in pins_for(role)
                },
                "files": known["files"] if known else _files(run, assets),
                # The download as fetched, and the file prepared from it: for
                # OpenStreetMap, the day the extract describes and the city crop.
                "raw_asset": manifest.raw_asset_json if manifest else None,
                "standardized_asset": manifest.standardized_asset_json
                if manifest
                else None,
                # What the loader stored: grid layers by the hash of their file,
                # features by the id of their generation in this database.
                "stored": manifest.feature_digests if manifest else {},
                "artifacts": [
                    {
                        "name": member.member_name,
                        "sha256": member.content_sha256,
                        "size_bytes": member.size_bytes,
                    }
                    for artifact in (manifest.required_artifacts if manifest else [])
                    for member in artifact.members
                ],
            }
        )
    inputs.sort(key=lambda entry: (entry["role"], entry["ingestion_run_id"]))
    return {
        "version": PROVENANCE_VERSION,
        "software": software,
        "boundary": _boundary(
            project_backend,
            geocoded=any(
                entry["role"] == "region" and entry["parameters"].get("kind") == "place"
                for entry in inputs
            ),
        ),
        "inputs": inputs,
    }


def outputs_computed_from(
    outputs: PhaseOutputRepository,
    project_id: str,
    *,
    phase: PhaseRunRow,
    generation_id: str | None,
) -> PhaseOutputRow | None:
    """The data preparation behind the results of ``generation_id``, the one served
    as indicator ``phase`` is published; ``None`` when it is not known.

    This phase's own results came from the data current as it started: another run
    may have prepared them again since. After a phase that failed in part, an earlier
    phase's results are still served, and that phase's output names their data."""
    if generation_id is None:
        return None
    if generation_id == phase.id:
        return outputs.output_at(
            project_id,
            "",
            "data_preparation",
            at=phase.started_at or datetime.now(UTC),
        )
    published = outputs.output_of_run(generation_id)
    if published is None or not published.upstream_output_ids_json:
        return None
    return outputs.get_output(published.upstream_output_ids_json[0])


def indicator_provenance(
    result_sets: Iterable[IndicatorResultSetRow],
    *,
    data_preparation: PhaseOutputRow | None,
) -> dict[str, Any]:
    """The published ``result_sets`` and the data preparation they came from."""
    software: dict[str, Any] = {}
    results: dict[str, Any] = {}
    for row in sorted(result_sets, key=lambda row: row.indicator_slug):
        # Every set carries the full list; most were computed with the same one.
        used = row.lineage_json.get("software") or {}
        key = canonical_digest(used)
        software[key] = used
        results[row.indicator_slug] = {
            "result_set_id": str(row.id),
            "completed_at": row.completed_at.isoformat() if row.completed_at else None,
            "network_mode": row.network_mode,
            "parameters": row.parameters_json,
            "input_fingerprint": row.input_fingerprint,
            "config_snapshot_id": str(row.config_snapshot_id),
            "code_version": row.code_version,
            "code": row.lineage_json.get("code"),
            "methodology": row.lineage_json.get("methodology"),
            "software": key,
        }
    return {
        "version": PROVENANCE_VERSION,
        "data_preparation": provenance_reference(data_preparation),
        "software": software,
        "results": results,
    }


def provenance_reference(output: PhaseOutputRow | None) -> dict[str, Any] | None:
    """``output`` and the SHA-256 of its record, for another record to name it by.
    The digest is ``None`` for an output published before records were kept."""
    if output is None:
        return None
    record = (output.artifact_manifest_json or {}).get("provenance")
    return {
        "phase_output_id": output.id,
        "phase_run_id": output.phase_run_id,
        "sha256": canonical_digest(record) if record is not None else None,
    }


__all__ = [
    "PROVENANCE_VERSION",
    "data_preparation_provenance",
    "indicator_provenance",
    "outputs_computed_from",
    "provenance_reference",
]
