"""Decide, by measurement, whether a DuckDB build can survive GHSCI's geometry
write path — and whether disabling geometry shredding is what makes it survive.

DuckDB 1.5.3 fatally invalidates a project database mid-apply
("Unsupported geometry type in legacy geometry"), and 1.5.4 reproduces the same
failure at the default ``geometry_minimum_shredding_size`` (30,000 rows). Every
real project crosses that threshold — Las Palmas alone holds 33,598 uniform-POINT
``sample_point`` features — so the question is not academic and cannot be answered
by reading release notes.

This probe reproduces the exact write shape ``storage/duckdb/feature.py`` uses
(Arrow relation -> ``ST_GeomFromHEXWKB`` -> RTREE-indexed ``GEOMETRY`` column ->
checkpoint -> retire-then-insert -> checkpoint -> close -> reopen -> full decode)
across a matrix of DuckDB versions and shredding settings, and reports which cells
survive.

**Dependency contract: stdlib + ``duckdb`` + ``pyarrow`` only.** Nothing from
``ghsci`` may be imported, because each matrix cell runs under a throwaway
virtualenv holding just those two wheels. That is also why the WKB below is
hand-packed rather than built with shapely: for a 2-D point,
``struct.pack("<BIdd", 1, 1, x, y).hex().upper()`` is byte-identical to
``loaders/builtins/_geometry.py``'s ``shapely.wkb.dumps(geom).hex().upper()``.

Two invocations, both supported:

* ``python -m ghsci.tools.duckdb_geometry_probe --in-process`` — runs from the
  installed wheel, so the release gate tests the artifact that actually ships.
* ``python <path-to-this-file> --cell ...`` — runs by file path, for throwaway
  virtualenvs that have no ``ghsci`` package at all.

Each cell runs in its **own process**: a DuckDB fatal may invalidate the
connection *or* terminate the process, and when it terminates, an in-process loop
would report one cell and die. A SIGABRT therefore surfaces as return code -6
rather than as a lost run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import venv
from pathlib import Path
from typing import Any

# Above DuckDB's default shredding threshold (30,000 rows/row-group), matching the
# 33,598 sample_point features measured on the bundled Las Palmas example.
DEFAULT_ROWS = 33_600
# One row under the threshold: the control that tells a shredding regression apart
# from a general geometry-write regression.
CONTROL_ROWS = 29_999

DEFAULT_VERSIONS = ("1.5.2", "1.5.4", "1.5.5")
DEFAULT_SHREDDING = (30_000, -1)
DEFAULT_REQUIRE = "1.5.5"

_RUN_A = "11111111-1111-1111-1111-111111111111"
_RUN_B = "22222222-2222-2222-2222-222222222222"

# Verdicts -> exit codes. A cell that dies natively never prints, so the parent
# reads its return code (-6 for SIGABRT) instead.
EXIT_PASS = 0
EXIT_ERROR = 1
EXIT_MISMATCH = 2
EXIT_RTREE_UNUSED = 4
EXIT_SHREDDING_INACTIVE = 5
EXIT_MATRIX_BROKEN = 3


def hexwkb(x: float, y: float) -> str:
    """Little-endian 2-D POINT WKB as upper-case hex.

    Byte-identical to ``shapely.wkb.dumps(Point(x, y)).hex().upper()`` — asserted
    by the loader-parity test rather than assumed.
    """
    return struct.pack("<BIdd", 1, 1, x, y).hex().upper()


def runtime_manifest(extension_dir: str | None) -> dict[str, str]:
    """The same fields ``storage/duckdb/connection.runtime_manifest`` logs at
    startup, so a probe line and a production log line are comparable field for
    field. Deliberately does not INSTALL: ``duckdb_extensions()`` reports the
    spatial build id without loading it, so this stays offline."""
    import duckdb  # noqa: PLC0415 - deferred so --help works without duckdb

    config: dict[str, Any] = {}
    if extension_dir:
        config["extension_directory"] = extension_dir
    con = duckdb.connect(":memory:", config=config)
    try:
        version = con.execute("SELECT * FROM pragma_version()").fetchone()
        row = con.execute(
            "SELECT extension_version FROM duckdb_extensions() "
            "WHERE extension_name = 'spatial'"
        ).fetchone()
    finally:
        con.close()
    build = f"{version[0]}/{version[1]}" if version else "unknown"
    return {
        "duckdb": duckdb.__version__,
        "duckdb_build": build,
        "spatial_build": (row[0] if row and row[0] else "unavailable"),
        "extension_dir": extension_dir or "<default>",
    }


def geometry_segment_types(con: Any, table: str = "curated.feature") -> list[str]:
    """Physical segment types of the geometry column.

    This is the probe's positive control. Shredding decomposes a uniform geometry
    column into primitive segments (``DOUBLE`` for X/Y), so an unshredded column
    reports ``GEOMETRY`` and a shredded one does not. Without this check a cell
    can report "pass with shredding enabled" while shredding never engaged —
    a green that proves nothing, which is exactly what happens at DuckDB's
    default ``storage_compatibility_version`` (see ``_connect``).
    """
    rows = con.execute(
        f"SELECT DISTINCT segment_type FROM pragma_storage_info('{table}') "
        "WHERE column_name = 'geometry' AND segment_type <> 'VALIDITY' "
        "ORDER BY 1"
    ).fetchall()
    return [r[0] for r in rows]


def _connect(
    path: str,
    *,
    shredding: int,
    extension_dir: str | None,
    storage_version: str | None = None,
) -> Any:
    """Open ``path`` the way a project database is opened, with the cell's own
    extension directory so it can never borrow a build made for another DuckDB.

    ``storage_version`` maps to DuckDB's ``storage_compatibility_version``, which
    **gates whether geometry shredding is written at all**. It defaults to
    ``v0.10.2``, and GHSCI never raises it, so a probe that leaves it alone
    measures the unshredded path no matter what ``shredding`` says.
    """
    import duckdb  # noqa: PLC0415

    config: dict[str, Any] = {}
    if extension_dir:
        config["extension_directory"] = extension_dir
    if storage_version:
        config["storage_compatibility_version"] = storage_version
    con = duckdb.connect(path, config=config)
    # GLOBAL scope = per DuckDB instance, so this one SET covers every cursor.
    con.execute(f"SET geometry_minimum_shredding_size = {int(shredding)}")
    # The probe may run against an empty per-version extension dir, so it installs
    # when needed. Production never does — see the plan's extension rules.
    try:
        con.execute("LOAD spatial")
    except duckdb.Error:
        con.execute("INSTALL spatial")
        con.execute("LOAD spatial")
    return con


def _insert_batch(con: Any, run_id: str, lo: int, hi: int, dy: float) -> None:
    """Mirror ``feature.bulk_insert_features``: register an Arrow table carrying
    HEXWKB strings and let DuckDB SELECT through ``ST_GeomFromHEXWKB``."""
    import pyarrow as pa  # noqa: PLC0415

    n = hi - lo
    con.register(
        "_feat_bulk_insert",
        pa.table(
            {
                "id": [f"{run_id[:8]}-0000-0000-0000-{i:012d}" for i in range(lo, hi)],
                "source_record_ref": [f"sp_{i}" for i in range(lo, hi)],
                "ingestion_run_id": [run_id] * n,
                "geometry_wkb_hex": [
                    hexwkb(-15.4 + i * 1e-5, 28.1 + dy + i * 1e-5)
                    for i in range(lo, hi)
                ],
                "is_current": [True] * n,
            }
        ),
    )
    try:
        con.execute(
            "INSERT INTO curated.feature ("
            " id, source_record_ref, ingestion_run_id, geometry, valid_to, is_current) "
            "SELECT id, source_record_ref, ingestion_run_id, "
            " ST_GeomFromHEXWKB(geometry_wkb_hex), NULL, is_current "
            "FROM _feat_bulk_insert"
        )
    finally:
        con.unregister("_feat_bulk_insert")


def run_cell(
    *,
    rows: int,
    shredding: int,
    extension_dir: str | None,
    storage_version: str | None = None,
) -> dict[str, Any]:
    """One matrix cell, in a throwaway database. Returns a JSON-ready verdict."""
    import pyarrow as pa  # noqa: PLC0415

    started = time.perf_counter()
    tmp = tempfile.mkdtemp(prefix="ghsci-duckdb-probe-")
    path = os.path.join(tmp, "project.duckdb")
    try:
        con = _connect(
            path,
            shredding=shredding,
            extension_dir=extension_dir,
            storage_version=storage_version,
        )
        con.execute("CREATE SCHEMA IF NOT EXISTS curated")
        # Mirrors migrations/v1/project/0002_features_and_observations.sql.
        # ``valid_to`` is required: the retire UPDATE below sets it.
        con.execute(
            """CREATE TABLE curated.feature(
                id                UUID     NOT NULL,
                source_record_ref TEXT     NOT NULL,
                ingestion_run_id  UUID     NOT NULL,
                geometry          GEOMETRY NOT NULL,
                valid_to          TIMESTAMP,
                is_current        BOOLEAN  NOT NULL)"""
        )
        con.execute(
            "CREATE INDEX rt_feature_geometry ON curated.feature USING RTREE (geometry)"
        )

        _insert_batch(con, _RUN_A, 0, rows, 0.0)
        con.execute("CHECKPOINT")  # #1 — shredding fires here, if it fires at all
        # Positive control, read straight after the checkpoint that would have
        # shredded: did the storage layout actually change? "GEOMETRY" segments
        # mean it did not.
        segments = geometry_segment_types(con)
        shredded = "GEOMETRY" not in segments

        # Retire-then-insert, the churn the 1.5.x fatals are blamed on. Half the
        # refs reappear in the replacement batch, so the UPDATE genuinely retires
        # ~rows/2 rather than degenerating into a no-op.
        keep = rows // 2
        con.register(
            "_feat_keep_refs", pa.table({"ref": [f"sp_{i}" for i in range(keep)]})
        )
        con.register("_feat_keep_runs", pa.table({"run": [_RUN_B]}))
        try:
            con.execute(
                "UPDATE curated.feature "
                "SET valid_to = now()::TIMESTAMP, is_current = FALSE "
                "WHERE is_current = TRUE "
                "AND source_record_ref NOT IN (SELECT ref FROM _feat_keep_refs) "
                "AND ingestion_run_id::VARCHAR NOT IN (SELECT run FROM _feat_keep_runs)"
            )
        finally:
            con.unregister("_feat_keep_refs")
            con.unregister("_feat_keep_runs")
        _insert_batch(con, _RUN_B, keep, rows, 0.5)
        con.execute("CHECKPOINT")  # #2
        con.close()

        # Reopen — the read-back gate. A bad shredded row group survives the write
        # and only surfaces here or at the next checkpoint.
        con = _connect(
            path,
            shredding=shredding,
            extension_dir=extension_dir,
            storage_version=storage_version,
        )
        total = con.execute("SELECT count(*) FROM curated.feature").fetchone()[0]
        current = con.execute(
            "SELECT count(*) FROM curated.feature WHERE is_current"
        ).fetchone()[0]
        # count(*) alone never touches the geometry column, so it cannot detect a
        # bad row group. These two force a full decode of every geometry.
        undecodable = con.execute(
            "SELECT count(*) FROM curated.feature WHERE ST_AsHEXWKB(geometry) IS NULL"
        ).fetchone()[0]
        # length(), not octet_length(): ST_AsHEXWKB returns VARCHAR and
        # octet_length(VARCHAR) is a BinderException.
        decoded_bytes = con.execute(
            "SELECT sum(length(ST_AsHEXWKB(geometry))) FROM curated.feature"
        ).fetchone()[0]

        # Executing ST_Within proves nothing about the index; the plan does.
        #
        # The envelope must be SELECTIVE or this check silently measures nothing.
        # It used to be (-16, 27, -15, 30), which encloses the entire fixture —
        # the points run along a diagonal from (-15.4, 28.1) to about
        # (-15.06, 28.44) — so the predicate matched ~100% of rows and DuckDB
        # correctly chose a sequential scan: an index lookup that returns nine
        # rows in ten is slower than reading the table. The probe then reported
        # `rtree_unused` on a perfectly healthy database and failed the release
        # gate. Verified on 1.5.5: at ~89% matched the plan is SEQ_SCAN, and at
        # 20%/1%/0.05% it is RTREE_INDEX_SCAN. The index was never the problem.
        #
        # This window covers roughly the first 1% of the diagonal, and both
        # batches' `dy` offsets, so it stays selective at every `rows` setting.
        rtree_envelope = "ST_MakeEnvelope(-15.4, 28.0, -15.396, 28.5)"
        plan = "\n".join(
            str(part)
            for row in con.execute(
                "EXPLAIN SELECT count(*) FROM curated.feature "
                f"WHERE ST_Within(geometry, {rtree_envelope})"
            ).fetchall()
            for part in row
        )
        # 2.0 renders human-readable operator names; do not mistake a display
        # change for an index regression. Still require the spatial operator.
        rtree_used = (
            re.search(r"RTREE[ _]+INDEX[ _]+SCAN", plan, re.IGNORECASE) is not None
        )
        # Recorded so the next person can see WHY the plan went the way it did.
        # A verdict of `rtree_unused` next to a match count near `total` means
        # the envelope has drifted wide again, not that the index broke.
        rtree_match_rows = con.execute(
            "SELECT count(*) FROM curated.feature "
            f"WHERE ST_Within(geometry, {rtree_envelope})"
        ).fetchone()[0]
        con.execute("CHECKPOINT")  # #3 — post-reopen
        con.close()

        expected_total = rows + (rows - keep)
        expected_current = rows
        counts = {
            "total": total,
            "current": current,
            "undecodable": undecodable,
            "decoded_bytes": decoded_bytes,
            "expected_total": expected_total,
            "expected_current": expected_current,
        }
        base = {
            "elapsed_seconds": time.perf_counter() - started,
            "counts": counts,
            "rtree_used": rtree_used,
            "rtree_match_rows": rtree_match_rows,
            "rtree_plan": plan,
            "shredded": shredded,
            "geometry_segments": segments,
        }
        if (
            total != expected_total
            or current != expected_current
            or undecodable != 0
            or not decoded_bytes
        ):
            return {"verdict": "mismatch", **base}
        # Both remaining checks say "the TEST is weaker than intended", not "the
        # database is bad" — a distinction that matters, because either one turns
        # a green into a green that proves nothing.
        if not rtree_used:
            return {"verdict": "rtree_unused", **base}
        if shredding >= 0 and not shredded:
            # Asked for shredding, got none: this cell did NOT exercise the
            # shredded write path, so its pass says nothing about the shredding
            # regression. Almost always storage_compatibility_version.
            return {"verdict": "shredding_inactive", **base}
        return {"verdict": "pass", **base}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _emit_cell(
    rows: int,
    shredding: int,
    extension_dir: str | None,
    storage_version: str | None = None,
) -> int:
    """Run one cell and print a single JSON line. Never raises: a caught failure is
    part of the result, and a native fatal never reaches this print at all."""
    result: dict[str, Any] = {
        "rows": rows,
        "shredding": shredding,
        "storage_version": storage_version or "<default>",
    }
    try:
        result["manifest"] = runtime_manifest(extension_dir)
    except Exception as exc:  # noqa: BLE001 - manifest is diagnostic, not the test
        result["manifest"] = {"duckdb": "unknown", "error": f"{type(exc).__name__}"}
    try:
        result.update(
            run_cell(
                rows=rows,
                shredding=shredding,
                extension_dir=extension_dir,
                storage_version=storage_version,
            )
        )
    except BaseException as exc:  # noqa: BLE001 - the failure IS the measurement
        result.update(
            {
                "verdict": "error",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        )
    print(json.dumps(result))
    return {
        "pass": EXIT_PASS,
        "mismatch": EXIT_MISMATCH,
        "rtree_unused": EXIT_RTREE_UNUSED,
        "shredding_inactive": EXIT_SHREDDING_INACTIVE,
    }.get(str(result.get("verdict")), EXIT_ERROR)


# --------------------------------------------------------------------------- #
# Matrix driver
# --------------------------------------------------------------------------- #


def _resolve_interpreter(
    version: str,
    overrides: dict[str, str],
    venv_root: Path,
    *,
    allow_install: bool,
) -> str | None:
    """Find a Python whose duckdb is exactly ``version``.

    Order: an explicit ``--python VER=PATH`` (lets a run reuse interpreters that
    already exist, e.g. this repo's stale ``venv/`` at 1.5.2 and ``.venv`` at
    1.5.4, for a zero-download matrix) -> a previously built throwaway venv ->
    build one. Never touches the project's own environment.
    """
    if version in overrides:
        path = overrides[version]
        if _duckdb_version(path) == version:
            return path
        return None

    candidate = venv_root / f"duckdb-{version}" / "bin" / "python"
    if candidate.exists() and _duckdb_version(str(candidate)) == version:
        return str(candidate)
    if not allow_install:
        return None

    target = venv_root / f"duckdb-{version}"
    venv.create(target, with_pip=True, clear=True)
    pip = str(target / "bin" / "pip")
    subprocess.run(
        [
            pip,
            "install",
            "--quiet",
            "--disable-pip-version-check",
            f"duckdb=={version}",
            "pyarrow",
        ],
        check=True,
    )
    return str(candidate) if _duckdb_version(str(candidate)) == version else None


def _duckdb_version(interpreter: str) -> str | None:
    try:
        out = subprocess.run(
            [interpreter, "-c", "import duckdb; print(duckdb.__version__)"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def _run_matrix(args: argparse.Namespace) -> int:
    venv_root = Path(args.venv_root)
    venv_root.mkdir(parents=True, exist_ok=True)
    overrides = dict(item.split("=", 1) for item in args.python)
    module_path = os.path.abspath(__file__)

    results: list[dict[str, Any]] = []
    for version in args.versions:
        interpreter = _resolve_interpreter(
            version, overrides, venv_root, allow_install=not args.no_install
        )
        # One shared extension dir per DuckDB version: the on-disk layout is
        # already version-keyed (v<ver>/<platform>/), so this isolates builds
        # without paying for a download per cell.
        ext_dir = str(venv_root / f"extensions-{version}")
        for rows in args.rows:
            for shredding in args.shredding:
                if interpreter is None:
                    results.append(
                        {
                            "version": version,
                            "rows": rows,
                            "shredding": shredding,
                            "verdict": "skipped",
                            "error": "no interpreter with that duckdb version",
                        }
                    )
                    continue
                results.append(
                    _run_one(
                        interpreter,
                        module_path,
                        version,
                        rows,
                        shredding,
                        ext_dir,
                        args.timeout,
                        args.storage_version,
                    )
                )

    _print_table(results)
    return _decide(results, args.require)


def _run_one(
    interpreter: str,
    module_path: str,
    version: str,
    rows: int,
    shredding: int,
    ext_dir: str,
    timeout: int,
    storage_version: str | None,
) -> dict[str, Any]:
    """One cell as a subprocess, invoked BY FILE PATH so a throwaway venv with no
    ``ghsci`` installed can run it."""
    proc = subprocess.run(
        [
            interpreter,
            module_path,
            "--cell",
            "--rows",
            str(rows),
            "--shredding",
            str(shredding),
            "--extension-dir",
            ext_dir,
            *(["--storage-version", storage_version] if storage_version else []),
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    combined = proc.stdout + proc.stderr
    payload: dict[str, Any] = {
        "version": version,
        "rows": rows,
        "shredding": shredding,
        "returncode": proc.returncode,
    }
    for line in proc.stdout.splitlines():
        try:
            payload.update(json.loads(line))
        except json.JSONDecodeError:
            continue
    if "verdict" not in payload:
        # Native death: the cell never reached its print.
        payload["verdict"] = "fatal" if proc.returncode not in (0,) else "unknown"
        payload["error"] = combined.strip().splitlines()[-1] if combined.strip() else ""
    lowered = combined.lower()
    payload["repro_message"] = "unsupported geometry type in legacy geometry" in lowered
    payload["fatal_marker"] = "duckdb::fatalexception" in lowered
    return payload


def _print_table(results: list[dict[str, Any]]) -> None:
    header = (
        f"{'duckdb':<8} {'rows':>7} {'shredding':>10} {'verdict':<14} {'rc':>4}  notes"
    )
    print(header)
    print("-" * len(header))
    for r in results:
        notes = []
        if r.get("repro_message"):
            notes.append("REPRO:legacy-geometry")
        if r.get("fatal_marker"):
            notes.append("FatalException")
        if r.get("verdict") == "rtree_unused":
            notes.append("rtree not used by plan")
        if r.get("verdict") == "shredding_inactive":
            notes.append("shredding never engaged -> cell proves nothing")
        if r.get("geometry_segments"):
            notes.append("segs=" + ",".join(r["geometry_segments"]))
        if r.get("error"):
            notes.append(str(r["error"])[:80])
        print(
            f"{r['version']:<8} {r['rows']:>7} {r['shredding']:>10} "
            f"{str(r.get('verdict')):<14} {str(r.get('returncode', '')):>4}  "
            + "; ".join(notes)
        )

    repro = [
        f"{r['version']}/shredding={r['shredding']}/rows={r['rows']}"
        for r in results
        if r.get("repro_message")
    ]
    print()
    if repro:
        print("reproduced the reported message in cell(s): " + ", ".join(repro))
    else:
        print("reported message not reproduced in any cell")


def _decide(results: list[dict[str, Any]], require: str) -> int:
    """The gate is the required version with shredding DISABLED at the large row
    count — that is the configuration production will run. The default-shredding
    cell is diagnostic: informative about upstream, not a release condition."""
    gate = [
        r
        for r in results
        if r["version"] == require
        and r["shredding"] == -1
        and r["rows"] == max(x["rows"] for x in results)
    ]
    if not gate:
        print(f"GATE BROKEN: no cell for duckdb=={require} with shredding=-1")
        return EXIT_MATRIX_BROKEN
    cell = gate[0]
    verdict = cell.get("verdict")
    if verdict == "pass":
        print(f"GATE PASS: duckdb=={require} with shredding=-1")
        return EXIT_PASS
    print(f"GATE FAIL: duckdb=={require} with shredding=-1 -> {verdict}")
    return {
        "mismatch": EXIT_MISMATCH,
        "rtree_unused": EXIT_RTREE_UNUSED,
        "shredding_inactive": EXIT_SHREDDING_INACTIVE,
    }.get(str(verdict), EXIT_ERROR)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--cell", action="store_true", help="run one cell in this process"
    )
    parser.add_argument(
        "--in-process",
        action="store_true",
        help="run the gate cell on this interpreter (release gate / contract test)",
    )
    parser.add_argument(
        "--rows", type=int, nargs="*", default=[CONTROL_ROWS, DEFAULT_ROWS]
    )
    parser.add_argument(
        "--shredding", type=int, nargs="*", default=list(DEFAULT_SHREDDING)
    )
    parser.add_argument("--versions", nargs="*", default=list(DEFAULT_VERSIONS))
    parser.add_argument("--require", default=DEFAULT_REQUIRE)
    parser.add_argument("--python", action="append", default=[], metavar="VER=PATH")
    parser.add_argument(
        "--venv-root",
        default=os.path.join(tempfile.gettempdir(), "ghsci-duckdb-probe-venvs"),
    )
    parser.add_argument("--no-install", action="store_true")
    parser.add_argument("--extension-dir", default=None)
    parser.add_argument(
        "--storage-version",
        default=None,
        help=(
            "DuckDB storage_compatibility_version. Geometry shredding is only "
            "WRITTEN at v1.5.0+; DuckDB defaults to v0.10.2 and GHSCI never "
            "raises it, so leaving this unset measures the unshredded path."
        ),
    )
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)

    if args.cell:
        rows = args.rows[0] if args.rows else DEFAULT_ROWS
        shredding = args.shredding[0] if args.shredding else -1
        return _emit_cell(rows, shredding, args.extension_dir, args.storage_version)

    if args.in_process:
        rows = args.rows[-1] if args.rows else DEFAULT_ROWS
        return _emit_cell(rows, -1, args.extension_dir, args.storage_version)

    return _run_matrix(args)


if __name__ == "__main__":
    raise SystemExit(main())
