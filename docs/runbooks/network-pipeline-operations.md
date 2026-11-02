# Street-network pipeline operations

This runbook operates entirely on the GHSCI host. It requires no feature-flag,
metrics, mail, or external scheduler service.

## Pre-deployment gate

Run the autonomous local qualification first. It loads
`$GHSCI_APP_DIR/.env`, then `./.env`, with exported environment values taking
precedence, and emits JSON that can be archived with the release:

```bash
make network-deployment-preflight
make network-recovery-drill
# or both, stopping on the first failure:
make network-deployment-gate
```

No API, database, mail account, network connection, or external monitoring
service is used. `preflight --env-file /path/to/.env` selects an explicit
deployment file.

1. Size the host from the observed end-to-end peak, not average usage, and do
   not treat the last observed peak as the ceiling. Rome was measured at
   6,635,438,080 bytes (6.18 GiB) locally, then later exceeded a 12 GiB ceiling
   at 12.02 GiB — a 21 MB overshoot, which is what a limit calibrated *to* the
   observed peak rather than well above it looks like when it fires. The
   shipped worker limit is 24 GiB, deliberately loose; it bounds a runaway
   process, it does not certify a city fits. Keep 2 GiB reserved for the
   API/OS.
2. Start the candidate and read admin-only `GET /api/v1/system/capacity`.
   `effective_max` must be at least 1 and `available_slots` must agree with the
   active run list. A zero means the host is intentionally too small for the
   configured safety envelope—resize it or set measured, reviewed limits.
3. Run one representative project with rollout mode `columnar_v1`. Confirm the
   run completes, its network manifest names `columnar_v1`, heartbeat age stays
   below 90 seconds, and peak RSS/scratch stay below 80% of their limits.
4. Back up the control plane, project databases, artifact tree, and raw-source
   cache. Verify the backup can be listed/read before enabling user traffic.

## Rollout mode

`GHSCI_EXECUTOR__NETWORK_BACKEND_ROLLOUT_MODE` defaults to `configured`: each
project runs the backend its own settings name. The other two values,
`legacy_osmnx_xml` and `columnar_v1`, force one backend for the whole box.
The percent-based `canary` mode retired with the finished `columnar_v1`
rollout: `canary` is no longer a valid value, and the API refuses to start
with it. Artifact identity includes the selected backend, so the two backends
never reuse each other's network artifacts.

## Immediate backend rollback

Do not edit project snapshots. Set:

```dotenv
GHSCI_EXECUTOR__NETWORK_BACKEND_ROLLOUT_MODE=legacy_osmnx_xml
```

Then run the ordinary deploy drain and service restart. Existing workers finish
under the backend recorded in their parameters; queued/new workers use legacy.
Because backend is in the loader parameters, the retry builds or reuses only a
legacy-compatible artifact. Preserve the failed run and diagnostics for review.

## The legacy fold's builder

A project whose methodology folds its street network the legacy way
(`legacy_v4_16`) has two builders that give the same network, bit for bit:
OSMnx and networkx (the *oracle*, the code the fold is defined by) and an engine
on arrays (`columnar_v1` with a `legacy_fold`). `GHSCI_EXECUTOR__LEGACY_FOLD_ENGINE`
chooses: `auto` runs the arrays and builds with OSMnx the few networks they cannot
promise an equal result for (the build log and the manifest say so:
`network_builder_fallback_used`, with `columnar_fold_set_order` or
`columnar_fold_impossible_pattern`); `oracle` builds every fold with OSMnx.

To go back to OSMnx, set it and run the ordinary deploy drain and restart:

```dotenv
GHSCI_EXECUTOR__LEGACY_FOLD_ENGINE=oracle
```

This touches no other project, unlike forcing `legacy_osmnx_xml` for the box. A
project whose `street_network.builder_backend` is `legacy_osmnx_xml` gets OSMnx
whatever the setting. The builder is part of the artifact's cache key, so going
back reuses the artifacts the oracle built and builds nothing the arrays made
again; both write the same `semantic_legacy_network_sha256` and the same parquet
bytes, which is how to compare them.

## Alert and recovery decision table

| Signal | Meaning | Action |
|---|---|---|
| `/health` fails repeatedly | API event loop/process unavailable | Let the systemd watchdog restart the API. Parent-liveness pipes terminate its workers. Startup reconciliation fails abandoned phase attempts. |
| `/health` green, `/ready` red, live heartbeat < 90 s | Worker/DB contention may be legitimate | Do not restart. Watch task transitions and resource trend. |
| Heartbeat > 90 s but resource values change | Native operation may still be progressing | Inspect durable run log; wait to 5 minutes unless its documented task deadline is lower. |
| Heartbeat > 5 min and resources/task state unchanged | Probable wedge | Cancel the workflow. The parent sends TERM to the process group and force-kills after the grace period. Retry once; roll back backend if network-specific. |
| `worker memory budget exceeded` | Process-tree RSS crossed hard limit | Keep evidence, use legacy rollback if candidate-specific, then resize or reduce concurrency only after profiling. Do not merely disable the limit. |
| `worker scratch budget exceeded` | New allocated scratch crossed hard limit | Check runaway intermediates/free disk; clean scratch only after all workflows are idle. |
| `effective_max=0` | Host cannot satisfy one worker plus reserve | Do not admit real users for applies. Increase RAM or set a lower empirically certified worker limit. |

## Disaster-recovery drill

Perform before first real-user deployment and quarterly thereafter:

The packaged `make network-recovery-drill` is the safe first layer: it hard-kills
a disposable parent and proves the production worker's real parent-liveness
watchdog exits in under the configured timeout. It never opens GHSCI data. The
live-host steps below remain necessary because only they exercise systemd,
storage locks, and startup reconciliation together.

1. Start a disposable project apply and record its run id and capacity entry.
2. Kill the API process (not the worker). Confirm the worker exits through the
   parent-liveness pipe and no process retains the project database.
3. Restart the API. Confirm startup reconciliation makes the abandoned attempt
   terminal, the project is readable, and a retry can complete.
4. Repeat by cancelling a live workflow. Confirm TERM reaches the process group,
   the run becomes terminal, capacity returns to its prior value, and no scratch
   or database lease remains.
5. Force `legacy_osmnx_xml`, restart through the admission drain, and retry.
   Confirm the manifest and diagnostics identify legacy and no columnar artifact
   is accepted as the output.
6. Restore `configured` mode only after the failure evidence is archived.

Pass criteria: no orphan worker, no non-terminal abandoned attempt, no stuck
project lock, correct backend identity, and capacity fully recovered.
