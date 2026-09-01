"""COPY-vs-unnest evidence harness for the Postgres columnar apply.

The review recommended replacing the ``unnest()`` bulk path with COPY-based
staging. That is a rewrite of the highest-traffic write surface, so the
decision is benchmark-first: this CLI measures the CURRENT path (and any
future candidate branch) with identical-row digests, and the acceptance bar
for adopting COPY is

    identical digests AND >= 25% median-wall gain at the melbourne scale
    AND no client-RSS regression.

Anything less closes the finding as "measured, not worth it".

Usage (mirrors certify_indicator_execution's shape, minus the fixture files —
the fixture here is deterministic in-process batch generation):

    python -m tests.perf.certify_columnar_apply run \
        --scale medium --trials 3 --output reports/certification/apply-a.json
    python -m tests.perf.certify_columnar_apply compare \
        --baseline apply-a.json --candidate apply-b.json

Wall clock covers the whole ``apply_curated_write_batch`` port call; RSS is
the CLIENT process delta (the server's memory is a ``work_mem`` budget, not
this codebase's artifact — same stance as ``_certify_postgres``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import struct
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

REPORT_SCHEMA_VERSION = 1

SCALES: dict[str, int] = {
    "small": 2_000,
    "medium": 100_000,
    "melbourne": 1_380_000,
    "stress": 5_000_000,
}

#: Adoption bar for a COPY candidate, per the remediation plan.
REQUIRED_WALL_GAIN = 0.25
RSS_TOLERANCE = 0.10


def _point_wkb(i: int, cols: int = 1024) -> bytes:
    x = (i % cols) * 0.0005
    y = (i // cols) * 0.0005
    return struct.pack("<BIdd", 1, 1, x, y)


def _batch(n: int, rig: dict[str, Any]) -> Any:
    import numpy as np

    from ghsci.loaders.columnar import (
        ColumnarCuratedBatch,
        ColumnarFeatures,
        ColumnarObservations,
    )

    now = datetime.now(UTC)
    features = ColumnarFeatures(
        ids=[uuid5(NAMESPACE_URL, f"ghsci-cert-apply/{i}") for i in range(n)],
        geometry_wkb=[_point_wkb(i) for i in range(n)],
        source_record_ref=[f"r-{i}" for i in range(n)],
        attributes_json=[{"k": i % 7} for i in range(n)],
        feature_type_id=rig["ftype_id"],
        type_slug="cell",
        source_id=rig["source_id"],
        ingestion_run_id=rig["run_id"],
        valid_from=now,
    )
    observations = ColumnarObservations(
        feature_idx=np.arange(n, dtype=np.int64),
        value_numeric=[float(i % 100) for i in range(n)],
        quality_flag=["ok"] * n,
        lineage_json=[{}] * n,
        attribute_key="population_total",
        unit="people",
        source_id=rig["source_id"],
        ingestion_run_id=rig["run_id"],
        valid_from=now,
    )
    return ColumnarCuratedBatch(
        features=features,
        observations=observations,
        materialize_applied_rows=False,
    )


def _open_rig(schema: str) -> tuple[Any, Any, dict[str, Any]]:
    """A registered project with the FK graph one apply needs."""
    from tests._support.backends import open_project
    from tests.perf._certify_postgres import open_backend

    backend = open_backend(schema)
    fixture = open_project(backend)
    handle = fixture.backend
    ftype = handle.feature_type.upsert_feature_type(
        type_slug="cell", name="Cell", geometry_family="point"
    )
    source = handle.source_catalog.register_or_get_source(
        slot_name="population",
        provider="cert",
        storage_type="raster",
        integration_role="population",
        loader="cert",
        upstream_version="v1",
        citation={"title": "t", "attribution": "a", "license": "l"},
    )
    rig = {
        "ftype_id": ftype.id,
        "source_id": source.id,
        "run_id": handle.contract_ingestion_run_id,
        "project_id": fixture.project_id,
    }
    return backend, handle, rig


def _digest(backend: Any, project_id: Any) -> str:
    """Order-independent identity of what the apply persisted."""
    h = hashlib.sha256()
    with backend._connections.connection() as conn:  # noqa: SLF001 - harness
        rows = conn.execute(
            "SELECT f.source_record_ref, encode(ST_AsBinary(f.geometry), 'hex'), "
            "f.attributes_json::text, o.value_numeric "
            "FROM feature f LEFT JOIN observation o "
            "ON o.feature_id = f.id AND o.is_current "
            "WHERE f.project_id = %s AND f.is_current AND f.type_slug = 'cell' "
            "ORDER BY f.source_record_ref",
            (project_id,),
        ).fetchall()
    for ref, wkb_hex, attrs_text, value in rows:
        # Explicit canonical serialisation, not repr(tuple): each part's text
        # form is pinned so a psycopg or Python upgrade cannot flip a digest.
        value_part = "" if value is None else f"{float(value):.9g}"
        h.update(f"{ref}|{wkb_hex}|{attrs_text}|{value_part}\n".encode())
    h.update(f"n={len(rows)}".encode())
    return h.hexdigest()


def _rss_bytes() -> int:
    import psutil

    return int(psutil.Process().memory_info().rss)


def run(scale: str, trials: int, output: Path) -> None:
    n = SCALES[scale]
    results: list[dict[str, Any]] = []
    digests: set[str] = set()
    for trial in range(trials):
        # PID-suffixed so two concurrent bench invocations cannot collide on
        # a schema (manual tool, but cheap insurance).
        schema = f"ghsci_cert_apply_{scale}_{trial}_{os.getpid()}"
        backend, handle, rig = _open_rig(schema)
        try:
            batch = _batch(n, rig)
            rss_before = _rss_bytes()
            started = time.perf_counter()
            handle.apply_curated_write_batch(batch)
            wall = time.perf_counter() - started
            rss_delta = _rss_bytes() - rss_before
            digest = _digest(backend, rig["project_id"])
            digests.add(digest)
            results.append(
                {
                    "wall_seconds": wall,
                    "client_rss_delta_bytes": rss_delta,
                    "digest": digest,
                }
            )
            print(
                f"trial {trial + 1}/{trials}: {wall:.3f}s, "
                f"rss +{rss_delta / 2**20:.1f} MiB",
                flush=True,
            )
        finally:
            backend.drop_schemas()
            backend.close()
    if len(digests) != 1:
        raise SystemExit(f"non-deterministic apply: {sorted(digests)}")
    walls = sorted(r["wall_seconds"] for r in results)
    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "kind": "columnar_apply",
        "backend": "postgres",
        "scale": scale,
        "n_features": n,
        "n_observations": n,
        "trials": results,
        "median_wall_seconds": statistics.median(walls),
        "max_wall_seconds": walls[-1],
        "median_client_rss_delta_bytes": statistics.median(
            r["client_rss_delta_bytes"] for r in results
        ),
        "digest": digests.pop(),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(f"wrote {output}")


def compare(baseline: Path, candidate: Path) -> None:
    a = json.loads(baseline.read_text())
    b = json.loads(candidate.read_text())
    for key in ("scale", "n_features", "kind"):
        if a[key] != b[key]:
            raise SystemExit(f"reports are not comparable: {key} differs")
    if a["digest"] != b["digest"]:
        raise SystemExit(
            "DIGEST MISMATCH — the candidate does not persist identical rows; "
            "no performance number matters until it does"
        )
    gain = 1.0 - (b["median_wall_seconds"] / a["median_wall_seconds"])
    # max(…, 1): a sub-byte or negative median delta is GC noise, not a
    # measurement — clamping keeps the ratio finite and monotone.
    rss_ratio = max(b["median_client_rss_delta_bytes"], 1) / max(
        a["median_client_rss_delta_bytes"], 1
    )
    print(f"digests identical: {a['digest'][:16]}…")
    print(
        f"median wall: {a['median_wall_seconds']:.3f}s -> "
        f"{b['median_wall_seconds']:.3f}s ({gain:+.1%})"
    )
    print(f"client RSS ratio: {rss_ratio:.2f}x")
    adopt = gain >= REQUIRED_WALL_GAIN and rss_ratio <= 1.0 + RSS_TOLERANCE
    print(
        "verdict: ADOPT the candidate"
        if adopt
        else "verdict: keep the current path (bar: "
        f">={REQUIRED_WALL_GAIN:.0%} wall gain, <= {1 + RSS_TOLERANCE:.2f}x RSS)"
    )
    if not adopt:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--scale", choices=sorted(SCALES), default="medium")
    p_run.add_argument("--trials", type=int, default=3)
    p_run.add_argument("--output", type=Path, required=True)
    p_cmp = sub.add_parser("compare")
    p_cmp.add_argument("--baseline", type=Path, required=True)
    p_cmp.add_argument("--candidate", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "run":
        run(args.scale, args.trials, args.output)
    else:
        compare(args.baseline, args.candidate)


if __name__ == "__main__":
    main()
