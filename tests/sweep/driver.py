"""Drive the real workflow API over the corpus. The sweep's only new logic.

Run as::

    python -m tests.sweep.driver --tier A --out reports/sweep/run.jsonl
    python -m tests.sweep.driver --case monaco/baseline --out /tmp/sweep.jsonl

Deliberately a script with a plan loop rather than a parametrized pytest suite:

- **Serial by construction.** ``executor.apply_in_subprocess`` forks a native
  GDAL/DuckDB stack per case, ``indicator_computation`` is always in-process
  and contends on the process-wide lock, and ``NetworkLoader`` serializes osmnx
  global mutation behind a module lock. xdist here is not merely unhelpful, it
  is wrong.
- **A case takes 15-20 minutes and downloads ~90 MB.** pytest's pass/fail
  semantics cannot distinguish "upstream is down" from "we broke it", and a
  many-hour parametrized run has no resume story.

Resume is free and needs no checkpoint file: the project id is
``uuid5(NAMESPACE, case_key)`` against a persistent data dir, so re-running a
completed case returns HTTP 200 ``nothing_to_do`` in about a second. That is the
same call as the idempotency check — the resume mechanism and one of the
invariants are one request.

Per-case failures are isolated the way ``data_parity/run_parity.py`` isolates
them: one region that cannot resolve must not cost the other eight their run.

**One sweep process at a time per data dir.** Without ``--base-url`` each
invocation boots its own uvicorn, and DuckDB takes an exclusive file lock on the
global database. Uvicorn shutdown is not instantaneous, so starting a second
invocation immediately after the first exits fails with ``Could not set lock on
file ... Conflicting lock is held in ... (PID n)``. Wait for the previous
process to exit, or share one server with ``--base-url``.

**Run it from the repository root.** ``GHSCI_SWEEP_DIR`` defaults to a relative
``.sweep`` and ``--out`` is usually relative too, so an invocation from
elsewhere silently starts a second, empty data directory — every case
recomputes from scratch and the shared cache buys nothing. The Makefile targets
handle this; a cron entry must ``cd`` first.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

from ghsci.api.app import create_app_from_deployment
from ghsci.indicators.metrics import PORTAL_GRAINS
from tests._support.live_server import live_server
from tests._support.workflow_http import seed_draft, start_workflow, wait_for_workflow
from tests.sweep.deployment import sweep_deployment
from tests.sweep.models import (
    CaseRecord,
    CorpusRegion,
    IndicatorSummary,
    LayerSummary,
    StatusObservation,
)
from tests.sweep.variants import VARIANTS, build_config

CORPUS_PATH = Path(__file__).parent / "corpus.yml"

SWEEP_NAMESPACE = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")
"""Fixed namespace so ``uuid5(NAMESPACE, case_key)`` is stable across machines
and runs. Changing it orphans every project in every existing sweep data dir."""

DEFAULT_DEADLINE_S = 7800.0
"""Must exceed ``executor.run_timeout_s`` (7200) or the client declares failure
on runs the server is still legitimately driving."""

POLL_INTERVAL_S = 2.0
"""The e2e default of 20 ms would be ~60,000 round trips through the DB gate on
a 20-minute phase — measuring the poller, not the pipeline. At 2 s the timing
error on a 15-minute phase is under a quarter of a percent."""


def case_key(region_key: str, variant: str) -> str:
    return f"{region_key}/{variant}"


def project_id_for(key: str) -> str:
    return str(uuid.uuid5(SWEEP_NAMESPACE, key))


def load_corpus(path: Path = CORPUS_PATH) -> list[CorpusRegion]:
    raw = yaml.safe_load(path.read_text()) or []
    return [CorpusRegion.model_validate(entry) for entry in raw]


def select_cases(
    regions: list[CorpusRegion],
    *,
    tier: str | None = None,
    only: str | None = None,
    variants: list[str] | None = None,
) -> list[tuple[CorpusRegion, str]]:
    """The plan: every (region, variant) pair this invocation should run."""
    wanted = variants or list(VARIANTS)
    for name in wanted:
        if name not in VARIANTS:
            raise SystemExit(f"unknown variant {name!r}; known: {sorted(VARIANTS)}")

    cases: list[tuple[CorpusRegion, str]] = []
    for region in regions:
        if tier and region.tier != tier:
            continue
        for variant in wanted:
            key = case_key(region.key, variant)
            if only and key != only:
                continue
            # A region with no verified feed skips the gtfs variant. That is a
            # recorded corpus fact, not a failure — it keeps "no PT indicators
            # here" from reading as breakage.
            if variant == "gtfs" and not region.expect.gtfs:
                continue
            cases.append((region, variant))
    return cases


class _Recorder:
    """Turns the poll loop into first-seen timings.

    The workflow endpoints carry no timestamps and there is no SSE route, so
    the poll is the only place a transition can be observed. Only the FIRST
    sighting of each (kind, key, status) is kept — every later poll would
    otherwise re-report a status that has not changed.
    """

    def __init__(self) -> None:
        self.t0 = time.monotonic()
        self.observations: list[StatusObservation] = []
        self._seen: set[tuple[str, str, str]] = set()

    def __call__(self, state: dict[str, Any]) -> None:
        for phase in state.get("phases", []):
            self._note("phase", phase.get("phase_key", "?"), phase.get("status", "?"))
            for task in phase.get("tasks", []) or []:
                self._note("task", task.get("task_key", "?"), task.get("status", "?"))

    def _note(self, kind: str, key: str, status: str) -> None:
        ident = (kind, key, status)
        if ident in self._seen:
            return
        self._seen.add(ident)
        self.observations.append(
            StatusObservation(
                kind=kind,  # type: ignore[arg-type]
                key=key,
                status=status,
                at_s=round(time.monotonic() - self.t0, 3),
            )
        )


def run_case(
    client: httpx.Client,
    region: CorpusRegion,
    variant: str,
    *,
    deadline_s: float = DEFAULT_DEADLINE_S,
    force: bool = False,
    methodology: str | None = None,
    grid_size_m: float | None = None,
) -> CaseRecord:
    """One (region, variant) through the workflow API."""
    key = case_key(region.key, variant)
    pid = project_id_for(key)
    record = CaseRecord(
        case_key=key,
        region_key=region.key,
        variant=variant,
        methodology=methodology,
        grid_size_m=grid_size_m,
        project_id=pid,
        started_at=datetime.now(UTC).isoformat(),
    )
    started = time.monotonic()

    if not region.is_pinned:
        # Refused here rather than submitted: an unpinned `place` region fails
        # with UnresolvableConfigError, and it does so after the config is
        # accepted — a diagnosable-in-one-second problem reported as a run
        # failure many minutes later.
        record.error = (
            f"region {region.key!r} has no osm_type/osm_id pin; "
            "run scripts/pin_corpus.py and commit the result"
        )
        record.duration_s = round(time.monotonic() - started, 3)
        return record

    config = build_config(
        region, variant, methodology=methodology, grid_size_m=grid_size_m
    )
    seed_draft(client, pid, config)

    # The CLI's `--force` maps to recompute_policy=always: it replans every phase
    # regardless of freshness but does NOT re-fetch
    # sources. That distinction is the whole reason `refresh` is never sent:
    # `refresh` re-downloads everything, costs ~90 MB per case and destroys
    # reproducibility, while `force` just recomputes from what is already
    # cached — which is exactly what a code change needs.
    # No `scenario_id` either: it always raises in this release.
    status, created = start_workflow(
        client,
        pid,
        recompute_policy="always" if force else "if_changed",
    )
    if status == 200 and created.get("status") == "nothing_to_do":
        # Already complete from an earlier invocation — this IS the resume path.
        # Outputs are still collected: the project holds real results, and a
        # resumed case that reported empty indicators and layers would fail
        # every invariant for the sole reason that it had already passed.
        record.status = "nothing_to_do"
        record.rerun_status = "nothing_to_do"
        collect_outputs(client, pid, record)
        record.duration_s = round(time.monotonic() - started, 3)
        return record
    if status != 202:
        record.error = f"workflow not accepted ({status}): {created}"
        record.duration_s = round(time.monotonic() - started, 3)
        return record

    record.workflow_run_id = created["workflow_run_id"]
    recorder = _Recorder()
    final = wait_for_workflow(
        client,
        record.workflow_run_id,
        timeout_s=deadline_s,
        poll_interval_s=POLL_INTERVAL_S,
        on_state=recorder,
    )
    record.status = final["status"]
    record.phases = final.get("phases", [])
    record.observations = recorder.observations

    # The idempotency probe: an identical unforced re-POST must find nothing to
    # do. It proves freshness fingerprinting works, and it is what lets an
    # interrupted sweep skip completed cases.
    #
    # ONLY on a case that succeeded. A failed workflow has nothing published, so
    # this POST is not a probe at all — it starts a whole second run, which then
    # executes unsupervised while the sweep moves on to the next region. That is
    # not hypothetical: it happened to Reykjavik, whose "failed" record was
    # quietly superseded 1 second later by a second workflow that succeeded,
    # burning compute mid-sweep and leaving the artifact describing a state the
    # database no longer had.
    if record.status == "succeeded":
        rerun_status, rerun = start_workflow(client, pid)
        record.rerun_status = (
            str(rerun.get("status")) if rerun_status == 200 else f"http_{rerun_status}"
        )

    collect_outputs(client, pid, record)
    record.duration_s = round(time.monotonic() - started, 3)
    return record


def collect_outputs(client: httpx.Client, pid: str, record: CaseRecord) -> None:
    """Everything the invariants read: indicators, layers, diagnostics, disk.

    Failures here are recorded per item and never raised: a case that computed
    correctly but whose GeoJSON read timed out should report exactly that, not
    disappear behind a driver traceback.
    """
    record.indicators = _collect_indicators(client, pid)
    record.layers = _collect_layers(client, pid)
    if record.status != "succeeded":
        record.diagnostics = _collect_diagnostics(client, record)
    health = _get_json(client, "/api/v1/health")
    if health is not None:
        record.server_code_version = health.get("code_version")
    record.results_code_version = _snapshot_code_version(client, pid)


def _snapshot_code_version(client: httpx.Client, pid: str) -> str | None:
    """The ``code_version`` on the project's most recent config snapshot.

    Snapshot creation is idempotent on ``(project_id, config_hash)`` and returns
    the existing row, so this stays stamped with the version in force when the
    config was first seen — which is what makes it useful for spotting results
    that predate the running code.
    """
    response = client.get(f"/api/v1/projects/{pid}/snapshots")
    if response.status_code != 200:
        return None
    snapshots = response.json()
    if not isinstance(snapshots, list) or not snapshots:
        return None
    latest = max(snapshots, key=lambda s: str(s.get("created_at") or ""))
    version = latest.get("code_version")
    return str(version) if version else None


def _get_json(
    client: httpx.Client, url: str, *, retry_409: bool = False
) -> dict[str, Any] | None:
    """GET returning parsed JSON, or ``None`` on any non-200.

    ``retry_409`` handles the settle race after a workflow reaches terminal:
    the values endpoints raise ``pipeline_running`` while the supervisor still
    holds the project DB. Bounded and short — five seconds of grace, not a
    retry policy. A dependency for this would be five lines of import to save
    five lines of loop.
    """
    for attempt in range(5):
        response = client.get(url)
        if response.status_code == 200:
            return dict(response.json())
        if not (retry_409 and response.status_code == 409):
            return None
        time.sleep(1.0 * (attempt + 1))
    return None


def _collect_indicators(client: httpx.Client, pid: str) -> list[IndicatorSummary]:
    listing = _get_json(client, f"/api/v1/projects/{pid}/indicators")
    if listing is None:
        return []
    summaries: list[IndicatorSummary] = []
    for item in listing.get("items", []):
        summary = IndicatorSummary(
            slug=item.get("slug", "?"),
            result_grain=item.get("result_grain", "?"),
            computed=bool(item.get("computed")),
            result_set_id=(
                str(item["result_set_id"]) if item.get("result_set_id") else None
            ),
        )
        if summary.result_set_id:
            _fill_values(client, pid, summary)
        summaries.append(summary)
    return summaries


def _fill_values(client: httpx.Client, pid: str, summary: IndicatorSummary) -> None:
    """Reduce one result set to count + extremes.

    Only the extremes are kept. A declared-range check needs nothing more, and
    keeping every value would multiply the artifact by four orders of magnitude
    to answer the same question.
    """
    url = f"/api/v1/projects/{pid}/indicator-results/{summary.result_set_id}/values"
    payload = _get_json(client, url, retry_409=True)
    if payload is None:
        # A compute intermediate answers 404 by design: it kept no rows (see
        # ``indicators/_ephemeral``). The rule is *imported*, not restated, so
        # promoting a grain to the portal cannot leave a stale copy here. The
        # values are in the generation snapshot's sample_point_results.parquet.
        if summary.result_grain not in PORTAL_GRAINS:
            summary.intermediate = True
            return
        summary.error = "values unavailable"
        return
    raw = payload.get("values") or {}
    values = [v for v in raw.values() if v is not None]
    summary.count = int(payload.get("count") or 0)
    summary.non_null = len(values)
    if values:
        summary.min_value = min(values)
        summary.max_value = max(values)
    # Bit-identity digest over the full payload (already in hand): the frozen
    # methodology baseline compares THIS, not just the extremes.
    canonical = json.dumps(
        sorted((str(k), v) for k, v in raw.items()), separators=(",", ":")
    )
    summary.values_sha256 = hashlib.sha256(canonical.encode()).hexdigest()


def _collect_layers(client: httpx.Client, pid: str) -> list[LayerSummary]:
    manifest = _get_json(client, f"/api/v1/projects/{pid}/layers")
    if manifest is None:
        return []
    layers: list[LayerSummary] = []
    for entry in manifest.get("layers", []):
        summary = LayerSummary(
            type_slug=entry.get("type_slug", "?"),
            count=int(entry.get("count") or 0),
        )
        _fill_geojson_bbox(client, pid, summary)
        layers.append(summary)
    return layers


def _fill_geojson_bbox(client: httpx.Client, pid: str, summary: LayerSummary) -> None:
    """Feature count and coordinate bounds of one layer's GeoJSON.

    The bounds are the point. ``sample_point`` is stored in the network's metric
    CRS rather than EPSG:4326, so a reader that assumes 4326 emits UTM metres
    into a document that declares lon/lat — and the matching map tile silently
    204s. Out-of-range coordinates catch that; a non-empty check would not.
    """
    payload = _get_json(
        client,
        f"/api/v1/projects/{pid}/layers/{summary.type_slug}/geojson",
        retry_409=True,
    )
    if payload is None:
        summary.error = "geojson unavailable"
        return
    features = payload.get("features") or []
    summary.geojson_features = len(features)
    lons: list[float] = []
    lats: list[float] = []
    for feature in features:
        _walk_coords((feature.get("geometry") or {}).get("coordinates"), lons, lats)
    if lons and lats:
        summary.lon_min, summary.lon_max = min(lons), max(lons)
        summary.lat_min, summary.lat_max = min(lats), max(lats)


def _walk_coords(node: Any, lons: list[float], lats: list[float]) -> None:
    """Collect every coordinate pair out of arbitrarily nested GeoJSON arrays."""
    if isinstance(node, list | tuple):
        if len(node) >= 2 and all(isinstance(v, int | float) for v in node[:2]):
            lons.append(float(node[0]))
            lats.append(float(node[1]))
            return
        for child in node:
            _walk_coords(child, lons, lats)


def _collect_diagnostics(
    client: httpx.Client, record: CaseRecord
) -> list[dict[str, Any]]:
    """Per-phase failure detail for a case that did not succeed.

    Keyed on the PHASE run id from ``PhaseSummary.id``, not the workflow run id:
    workflow incidents are recorded against the phase run. The endpoint degrades
    rather than 404s when neither ledger knows the id.
    """
    out: list[dict[str, Any]] = []
    for phase in record.phases:
        if phase.get("status") == "succeeded":
            continue
        detail = _get_json(client, f"/api/v1/runs/{phase.get('id')}/diagnostics")
        if detail is not None:
            detail["phase_key"] = phase.get("phase_key")
            out.append(detail)
    return out


@contextmanager
def _client(base_url: str | None) -> Iterator[httpx.Client]:
    """Either a client onto an already-running deployment, or one onto a server
    this process owns for the duration of the sweep."""
    if base_url:
        with httpx.Client(base_url=base_url, timeout=60.0) as client:
            yield client
        return
    app = create_app_from_deployment(sweep_deployment())
    with live_server(app, client_timeout_s=60.0) as client:
        yield client


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=CORPUS_PATH)
    parser.add_argument("--tier", choices=["A", "B", "C"], default=None)
    parser.add_argument(
        "--case", dest="only", default=None, help="e.g. monaco/baseline"
    )
    parser.add_argument("--variants", default=None, help="comma-separated")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--deadline-s", type=float, default=DEFAULT_DEADLINE_S)
    parser.add_argument(
        "--methodology",
        choices=["legacy_v0", "v1", "legacy_v4_16"],
        default=None,
        help=(
            "override ProjectConfig.methodology for every case. Deliberately "
            "not a variant: a variant changes the case key and therefore the "
            "project and every feature id, leaving two arms with nothing to "
            "align on. As an override both arms share one project, so a v0->v1 "
            "diff compares methodologies rather than two unrelated ingests. "
            "Pair it with --force, and send the two arms to the same "
            "GHSCI_SWEEP_DIR."
        ),
    )
    parser.add_argument(
        "--grid-size-m",
        type=float,
        default=None,
        help=(
            "override PopulationConfig.grid_size_m (default 100). Re-tessellates "
            "the region, so the cells are different features and no per-cell "
            "delta exists across two runs — the region-grain city figures are "
            "what is comparable."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "replan every phase regardless of freshness. Needed after ANY change "
            "to indicator or loader code: phase freshness is derived from the "
            "config alone, so a code change leaves phases 'current' and a re-run "
            "answers nothing_to_do over stale results. Does not re-download "
            "sources (that is --refresh, which the sweep never sends)."
        ),
    )
    args = parser.parse_args(argv)

    regions = load_corpus(args.corpus)
    cases = select_cases(
        regions,
        tier=args.tier,
        only=args.only,
        variants=args.variants.split(",") if args.variants else None,
    )
    if not cases:
        print("no cases selected", file=sys.stderr)
        return 2

    args.out.parent.mkdir(parents=True, exist_ok=True)
    failures = 0
    with args.out.open("w") as sink:
        with _client(args.base_url) as client:
            for index, (region, variant) in enumerate(cases, start=1):
                key = case_key(region.key, variant)
                print(f"[{index}/{len(cases)}] {key}", file=sys.stderr, flush=True)
                try:
                    record = run_case(
                        client,
                        region,
                        variant,
                        deadline_s=args.deadline_s,
                        force=args.force,
                        methodology=args.methodology,
                        grid_size_m=args.grid_size_m,
                    )
                except Exception as exc:  # noqa: BLE001 — isolation is the point
                    # One region that cannot resolve must not cost the other
                    # eight their run. Same discipline as data_parity's loop.
                    record = CaseRecord(
                        case_key=key,
                        region_key=region.key,
                        variant=variant,
                        methodology=args.methodology,
                        grid_size_m=args.grid_size_m,
                        project_id=project_id_for(key),
                        started_at=datetime.now(UTC).isoformat(),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                sink.write(json.dumps(record.model_dump(mode="json")) + "\n")
                sink.flush()  # a killed sweep keeps everything it finished
                if record.error or record.status not in ("succeeded", "nothing_to_do"):
                    failures += 1
                    print(
                        f"    ! {record.error or record.status}",
                        file=sys.stderr,
                        flush=True,
                    )
                else:
                    print(
                        f"    {record.status} in {record.duration_s}s",
                        file=sys.stderr,
                        flush=True,
                    )

    print(f"\n{len(cases) - failures}/{len(cases)} ok -> {args.out}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
