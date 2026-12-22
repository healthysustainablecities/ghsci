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
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import shapely

from ghsci._code_identity import software_versions, tippecanoe_version
from ghsci._hashing import canonical_digest
from ghsci.loaders.builtins.region import analysis_region
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.cache_catalog import ProjectSourcePin
from ghsci.storage.interfaces.indicator_result import IndicatorResultSetRow
from ghsci.storage.interfaces.workflow import PhaseOutputRow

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


def data_preparation_provenance(
    project_backend: Any, *, phase_run_id: RunId, pins_for: PinsFor
) -> dict[str, Any]:
    """Every input the data preparation ``phase_run_id`` made or reused.

    Read as the phase is published, before another run can start: only then are
    the project's pins the sources this phase read. A loader that failed (an
    optional one) has no succeeded run here, so the pin it left from an earlier
    run is not claimed as an input of this one."""
    sources = {row.id: row for row in project_backend.source_catalog.list()}
    files: dict[Any, list[dict[str, Any]]] = {}
    for asset in project_backend.file_asset.list_assets(zone="raw"):
        files.setdefault(asset.ingestion_run_id, []).append(
            {
                "name": asset.metadata_json.get("original_name")
                or asset.storage_uri.rsplit("/", 1)[-1],
                "format": asset.format,
                "sha256": asset.sha256,
                "size_bytes": asset.size_bytes,
                "recorded_at": asset.created_at.isoformat(),
            }
        )
    inputs = []
    for run in project_backend.ingestion_run.list_by_phase_run(phase_run_id):
        if run.status != "succeeded":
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
                "config_snapshot_id": str(run.config_snapshot_id),
                "source_content_sha256": run.source_content_sha256,
                "parameters": _short(run.parameters_json),
                "details": _short(run.details_json),
                # What each upstream source resolved to: its address, release,
                # scene ids and content hash, as the pin that a rerun reads.
                "sources": {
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
                "files": files.get(run.id, []),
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
        # osmium-tool cuts the city out of the extract and is not a library; its
        # banner reads as tippecanoe's does.
        "software": {
            **software_versions(),
            "osmium-tool": tippecanoe_version("osmium"),
        },
        "boundary": _boundary(
            project_backend,
            geocoded=any(
                entry["role"] == "region" and entry["parameters"].get("kind") == "place"
                for entry in inputs
            ),
        ),
        "inputs": inputs,
    }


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
    "provenance_reference",
]
