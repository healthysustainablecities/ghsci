"""A saved snapshot as one zip, to archive, to publish, or to read years from now
without this application (ADR 0036).

The zip is an RO-Crate 1.3: ``ro-crate-metadata.json`` describes every file, its
source, licence and SHA-256, and the run that made the results, as a Process Run
Crate 0.6. ``snapshot.json`` is the snapshot's whole record.

It leaves the server, so what only the server may know stays behind: paths,
credentials, and the links of timetables, which may be private. A timetable or a
population file goes in only under a licence known to be open. Any other is described
with its SHA-256 and left out.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote
from uuid import UUID

from ghsci._hashing import sha256_file
from ghsci.api.city_snapshots import read_manifest, snapshots_dir
from ghsci.api.errors import SnapshotUnusableError
from ghsci.catalog.attribution import ODBL_NOTICE, licence_of
from ghsci.catalog.vintages import InputVintage, input_vintages
from ghsci.redaction import Redactor, redact_secrets

_CRATE = "https://w3id.org/ro/crate/1.3"
_PROFILE = "https://w3id.org/ro/wfrun/process/0.6"
_SOFTWARE = "https://github.com/healthysustainablecities/ghsci"

#: What a third party publishes on terms of its own, which may not allow a copy.
_ON_TERMS = frozenset({"gtfs", "raster_grid"})
#: What each step that works something out reads, as its loader declares. The loaders
#: themselves are too heavy to import here, so a test holds the two together.
READS = {
    "custom_areas": {"region", "raster_grid"},
    "greenness": {"region", "raster_grid", "open_space", "ndvi_year", "custom_areas"},
    "heat_season": {"region"},
    "landsat_hot_season": {"region", "heat_season"},
    "ndvi_year": {"region"},
    "network": {"region", "osm"},
    "open_space": {"region", "osm"},
    "s2_hot_season": {"region", "heat_season"},
    "urban_heat": {
        "region",
        "raster_grid",
        "heat_season",
        "landsat_hot_season",
        "s2_hot_season",
    },
}

_OPEN_LICENCE = re.compile(
    r"(cc0|cc-by(-sa)?|odbl|odc-by|pddl)(-\d[\d.]*)?"
    r"|https?://(www\.)?creativecommons\.org/"
    r"(licenses/by(-sa)?|publicdomain/(zero|mark))/.*"
    r"|https?://(www\.)?opendatacommons\.org/licenses/(odbl|by|pddl)/.*",
    re.IGNORECASE,
)

_MEDIA_TYPES = {
    ".geojson": "application/geo+json",
    ".json": "application/json",
    ".md": "text/markdown",
    ".parquet": "application/vnd.apache.parquet",
    ".pdf": "application/pdf",
    ".tif": "image/tiff",
    ".zip": "application/zip",
}

#: What each file of the results holds (``spatial.snapshots``).
_RESULTS = {
    "grid_cell.parquet": "The squares of the grid.",
    "custom_area.parquet": "The areas the project's owner gave.",
    "indicator_results.parquet": "Each indicator's value for each square, area and "
    "the city, with its quality flag where recorded.",
    "observations.parquet": "What was measured of each shape before any indicator, "
    "such as its population.",
    "region.parquet": "The study area, and the area around it that was read.",
    "sample_point.parquet": "The points along the streets that distances are "
    "measured from.",
    "sample_point_results.parquet": "Each indicator's value at each of those points.",
    "scope.parquet": "The study area and the squares the results are reported for.",
}

_CHUNK = 1 << 20


def is_open_licence(licence: str | None) -> bool:
    """Whether ``licence`` is known to let anybody pass a copy on. Words nobody can
    check by machine are not."""
    named = re.sub(r"\s+", "-", (licence or "").strip())
    return _OPEN_LICENCE.fullmatch(named) is not None


# ---- What may leave the server ----------------------------------------------


def _file_name(path: str) -> str:
    """The path in the zip: one any system can write, without a link's query."""
    return re.sub(r"[^\w./ -]", "_", redact_secrets(path).split("?")[0])


def _public(value: Any, *, timetable: bool = False) -> Any:
    """``value`` without the server's paths, and without a timetable's links."""
    if isinstance(value, dict):
        timetable = timetable or value.get("role") == "gtfs"
        return {
            key: item
            # The credit a publisher asks for, and its licence, are made to be shown.
            if key in ("license", "attribution", "citations", "citations_json")
            else _public(item, timetable=timetable or key == "gtfs")
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_public(item, timetable=timetable) for item in value]
    if isinstance(value, str):
        if value.startswith(("/", "file:")):
            return PurePosixPath(value).name
        if timetable and "://" in value:
            return "[private link]"
    return value


def _record(manifest: dict[str, Any], files: list[dict[str, Any]]) -> dict[str, Any]:
    redactor = Redactor(Path("/"))  # every path is dealt with in _public
    public: dict[str, Any] = redactor.json_value(_public(manifest))
    gone = [{**f, "path": _file_name(f["path"])} for f in manifest["not_kept"]]
    listed = [{k: v for k, v in file.items() if k != "inputs"} for file in files]
    return {**public, "files": listed, "not_kept": gone}


# ---- The description ---------------------------------------------------------


def _ref(name: str) -> dict[str, str]:
    return {"@id": name}


def _one(values: list[Any]) -> Any:
    """The value itself where there is one, as the standard asks."""
    return values[0] if len(values) == 1 else values


def _about(file: dict[str, Any], inputs: list[InputVintage]) -> str:
    folder, name = file["path"].split("/")[0], PurePosixPath(file["path"]).name
    if folder == "reports":
        return "A report made from the results."
    if folder == "results":
        return _RESULTS.get(name, "Part of the results.")
    sources = "; ".join(dict.fromkeys(inputs[n - 1].title for n in file["inputs"]))
    # Which of them a layer is made from, its step does not say.
    about = f"An input, from a step that reads: {sources}." if sources else "An input."
    if file["included"]:
        return about
    return f"{about} Not in this archive: its licence is not known to allow a copy."


def _iri(path: str) -> str:
    """The path as the crate names it: only what is special in an address escaped."""
    return "".join(c if ord(c) > 127 else quote(c) for c in path)


def _origins(
    file: dict[str, Any], inputs: list[InputVintage]
) -> list[tuple[int, InputVintage]]:
    """The inputs a kept file is, or is worked out from."""
    parts = file["path"].split("/")
    if parts[0] != "inputs":
        return []
    roles = _reads(parts[1])
    read = [(n, i) for n, i in enumerate(inputs, start=1) if i.role in roles]
    return [(n, i) for n, i in read if i.sha256 == file["sha256"]] or read


def _reads(role: str) -> set[str]:
    """The step ``role`` and every one it reads, directly or through another."""
    found, left = {role}, [role]
    while left:
        new = READS.get(left.pop(), set()) - found
        found |= new
        left += new
    return found


def _left_out(path: str, origins: list[tuple[int, InputVintage]]) -> bool:
    """Whether the file stays behind. One the record says nothing of does too."""
    return path.split("/")[1] in _ON_TERMS and not (
        origins and all(is_open_licence(i.licence) for _, i in origins)
    )


def _licence_entity(licence: str) -> dict[str, Any]:
    name, _, url = licence_of(licence)
    return {
        "@id": url or f"#licence-{quote(name)}",
        "@type": "CreativeWork",
        "name": name,
        "description": f"The licence as the source states it: {name}",
    }


def _input_entity(number: int, one: InputVintage) -> dict[str, Any]:
    said = {
        "@id": f"#input-{number}",
        "@type": "CreativeWork",
        "name": one.title,
        "description": "A projection by its publisher, not a measurement."
        if one.projection
        else None,
        "creditText": one.attribution,
        "temporalCoverage": one.describes,
        "version": one.release,
        "sdDatePublished": one.retrieved_at and one.retrieved_at.isoformat(),
        "url": one.url and redact_secrets(one.url),
        "sha256": one.sha256,
        "identifier": _one(one.scene_ids) or None,
        "license": one.licence and _ref(_licence_entity(one.licence)["@id"]),
    }
    return {key: value for key, value in said.items() if value}


def _crate(
    manifest: dict[str, Any],
    inputs: list[InputVintage],
    files: list[dict[str, Any]],
    texts: dict[str, str],
) -> dict[str, Any]:
    versions = sorted(
        {
            row["code_version"]
            for row in manifest["provenance"]["indicator_computation"][
                "results"
            ].values()
        }
    )
    parts = [
        {
            "@id": _iri(file["path"])
            if file["included"]
            else f"#left-out-{file['sha256'][:8]}",
            "@type": "File",
            "name": PurePosixPath(file["path"]).name,
            "description": _about(file, inputs),
            "contentSize": str(file["size_bytes"]),
            "encodingFormat": _MEDIA_TYPES.get(
                PurePosixPath(file["path"]).suffix.lower(), "application/octet-stream"
            ),
            "sha256": file["sha256"],
            **(
                {"isBasedOn": _one([_ref(f"#input-{n}") for n in file["inputs"]])}
                if file["inputs"]
                else {}
            ),
            **({} if file["included"] else {"localPath": file["path"]}),
        }
        for file in files
    ]
    used, made = (
        [
            _ref(part["@id"])
            for part, file in zip(parts, files, strict=True)
            if file["path"].startswith("inputs/") is is_input
        ]
        for is_input in (True, False)
    )
    own = [
        {
            "@id": name,
            "@type": "File",
            "name": name,
            "description": description,
            "contentSize": str(len(texts[name].encode())),
            "encodingFormat": _MEDIA_TYPES[PurePosixPath(name).suffix],
        }
        for name, description in (
            ("README.md", "What this archive holds, in words."),
            (
                "snapshot.json",
                "The whole record: settings, inputs, satellite scenes, methods, "
                "software and library versions.",
            ),
        )
    ]
    licences = {
        entity["@id"]: entity
        for entity in (_licence_entity(i.licence) for i in inputs if i.licence)
    }
    root = {
        "@id": "./",
        "@type": "Dataset",
        "name": f"{manifest['project']['name']}: {manifest['label']}",
        "description": "Indicators of a healthy and sustainable city, with the data, "
        "settings and software they were computed with.",
        "datePublished": manifest["saved_at"][:10],
        "temporalCoverage": str(manifest["settings"]["config"]["target_year"]),
        "creditText": "; ".join(_credits(inputs)),
        "license": _ref("#licences"),
        "conformsTo": _ref(_PROFILE),
        "hasPart": [_ref(e["@id"]) for e in (*own, *parts)],
        "mentions": _ref("#run"),
    }
    return {
        "@context": f"{_CRATE}/context",
        "@graph": [
            {
                "@id": "ro-crate-metadata.json",
                "@type": "CreativeWork",
                "about": _ref("./"),
                "conformsTo": _ref(_CRATE),
            },
            root,
            {
                "@id": _PROFILE,
                "@type": ["CreativeWork", "Profile"],
                "name": "Process Run Crate",
                "version": "0.6",
            },
            {
                "@id": "#licences",
                "@type": "CreativeWork",
                "name": "The licences of the sources",
                "description": "No one licence covers this archive. Each input states "
                "its own, and the results are made from all of them.",
            },
            {
                "@id": _SOFTWARE,
                "@type": "SoftwareApplication",
                "name": "GHSCI",
                "url": _SOFTWARE,
                "version": ", ".join(versions),
            },
            {
                "@id": "#run",
                "@type": "CreateAction",
                "name": "Compute the indicators",
                "description": "Prepare the inputs and compute the indicators, with "
                "the settings in snapshot.json.",
                "endTime": datetime.fromisoformat(manifest["results_at"]).isoformat(
                    timespec="seconds"
                ),
                "instrument": _ref(_SOFTWARE),
                # Some inputs left no file, such as scenes that only rank the months.
                "object": used
                + [
                    _ref(f"#input-{n}")
                    for n in range(1, len(inputs) + 1)
                    if not any(n in file["inputs"] for file in files)
                ],
                "result": made,
            },
            *own,
            *parts,
            *(_input_entity(n, i) for n, i in enumerate(inputs, start=1)),
            *licences.values(),
        ],
    }


def _credits(inputs: list[InputVintage]) -> list[str]:
    return list(dict.fromkeys(i.attribution for i in inputs if i.attribution))


def _readme(
    manifest: dict[str, Any], inputs: list[InputVintage], files: list[dict[str, Any]]
) -> str:
    left_out = [f for f in files if not f["included"]]
    lines = [
        f"# {manifest['project']['name']}: {manifest['label']}",
        "",
        "A saved snapshot of a city's indicators, computed on "
        f"{manifest['results_at'][:10]} with GHSCI ({_SOFTWARE}).",
        "",
        "- `results/`: the indicators, as Parquet tables (GeoParquet where they have "
        "shapes)",
        "- `inputs/`: the data they were computed from",
        "- `reports/`: the PDF reports made from them, if any",
        "- `snapshot.json`: the settings, methods, satellite scenes, and software and "
        "library versions",
        "- `ro-crate-metadata.json`: every file with its source, licence and SHA-256, "
        "in the RO-Crate 1.3 standard",
        "",
        "To compute the indicators again exactly, use the software version and the "
        "library versions in `snapshot.json`.",
        "",
        "## Sources",
        "",
        *(
            f"- {i.title}"
            + (f", {i.describes}" if i.describes else "")
            + (" (projection)" if i.projection else "")
            + (f", release {i.release}" if i.release else "")
            + f". Licence: {i.licence or 'not stated'}."
            + (f" {i.attribution}" if i.attribution else "")
            for i in inputs
        ),
    ]
    if any(i.role == "osm" for i in inputs):
        lines += ["", ODBL_NOTICE]
    if left_out:
        lines += [
            "",
            "## Left out",
            "",
            "Their licence is not known to allow a copy. Ask the publisher for the "
            "file, and check it by its SHA-256.",
            "",
            *(
                f"- {', '.join(inputs[n - 1].title for n in f['inputs'])}: "
                f"`{f['path']}`, SHA-256 `{f['sha256']}`"
                for f in left_out
            ),
        ]
    return "\n".join(lines) + "\n"


# ---- The zip -----------------------------------------------------------------


class _Sink:
    """What the zip has written since it was last asked."""

    def __init__(self) -> None:
        self._held = bytearray()

    def write(self, data: bytes) -> int:
        self._held += data
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        taken = bytes(self._held)
        self._held.clear()
        return taken


def _zip(
    texts: dict[str, str], blobs: list[tuple[str, Path]], saved: datetime
) -> Iterator[bytes]:
    """The zip, piece by piece, so that no copy of it is made on the server."""
    sink = _Sink()

    def member(name: str, size: int) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name, date_time=saved.timetuple()[:6])
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        info.file_size = size  # so that one over 4 GB gets the room it needs
        return info

    with zipfile.ZipFile(sink, "w") as bundle:  # type: ignore[call-overload]
        for name, text in texts.items():
            content = text.encode()
            bundle.writestr(member(name, len(content)), content)
        for name, path in blobs:
            info = member(name, path.stat().st_size)
            with path.open("rb") as source, bundle.open(info, "w") as target:
                while chunk := source.read(_CHUNK):
                    target.write(chunk)
                    yield sink.take()
    yield sink.take()


def export_snapshot(artifacts: Path, snapshot_id: UUID) -> tuple[str, Iterator[bytes]]:
    """The name of the snapshot's zip and its bytes.

    Every file is hashed before the first byte is given: a download that has begun
    cannot say what is wrong. Raises :class:`SnapshotUnusableError`."""
    manifest = read_manifest(artifacts, snapshot_id)
    blobs = snapshots_dir(artifacts) / "sha256"
    inputs = input_vintages(
        manifest["provenance"]["data_preparation"],
        manifest["settings"]["resolved_sources"],
    )
    files, included = [], []
    for file in manifest["files"]:
        origins = _origins(file, inputs)
        path, blob = _file_name(file["path"]), blobs / file["sha256"]
        left_out = _left_out(file["path"], origins)
        if not left_out:
            if not blob.is_file() or sha256_file(blob) != file["sha256"]:
                raise SnapshotUnusableError(
                    f"The snapshot's file {path} is missing or damaged."
                )
            included.append((path, blob))
        files.append(
            {
                "path": path,
                "sha256": file["sha256"],
                "size_bytes": file["size_bytes"],
                "included": not left_out,
                "inputs": [n for n, _ in origins],
            }
        )

    def as_json(value: Any) -> str:
        return json.dumps(value, indent=1, ensure_ascii=False)

    texts = {
        "README.md": _readme(manifest, inputs, files),
        "snapshot.json": as_json(_record(manifest, files)),
    }
    texts["ro-crate-metadata.json"] = as_json(_crate(manifest, inputs, files, texts))
    name = re.sub(
        r'[\\/:*?"<>|\x00-\x1f]',
        "_",
        f"{manifest['project']['name']} {manifest['label']}",
    )
    saved = datetime.fromisoformat(manifest["saved_at"])
    return f"{name}.zip", _zip(texts, included, saved)


__all__ = ["READS", "export_snapshot", "is_open_licence"]
