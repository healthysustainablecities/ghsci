# Rome columnar street-network Phase 6 — deployment qualification

Date: 2026-08-15

Decision: **NO-GO on this host until data-volume free space is increased**

## Scope

Phase 5 completed the planned implementation. Phase 6 is the release gate before
real-user rollout: prove the configured resource envelope against the actual
host, prove worker parent-death recovery without touching user data, and retain
the legacy backend until an observed canary/rollback window is clean.

The gate is a Python-only local CLI. It uses no API server, database, mail
account, network request, feature-flag service, or monitoring server.

## Measured host verdict

`python -m ghsci.tools.network_deployment_gate preflight` loaded the deployment
configuration and measured:

| Gate | Observed | Required | Result |
|---|---:|---:|---|
| Installed memory | 64 GiB | one worker + 2 GiB reserve | Pass |
| RAM-derived worker capacity | 3 | >= 1 | Pass |
| Worker memory limit | 12 GiB | enforced | Pass |
| Rome end-to-end headroom | 1.942× over 6,635,438,080 bytes | >= 1.5× | Pass |
| Worker scratch limit | 20 GiB | enforced | Pass |
| Disk-derived worker capacity | 0 (13,343,838,208 bytes free / 20 GiB) | >= 1 | **Fail** |
| Rollout mode | `configured`, 0% canary | reviewed intent | Warning |

Runtime workflow admission now uses the same disk-derived capacity calculation,
so this host queues new applies instead of starting one that cannot fit its
enforced scratch allowance. The admin capacity endpoint reports both memory- and
scratch-derived slot counts.

The repository's disposable cache, scratch, artifacts, and project databases
total roughly 7 GiB, while the containing volume is 99% used. Clearing every
disposable GHSCI cache/scratch file would still not reliably satisfy the 20 GiB
gate. The correct action is to free or add capacity on the containing volume,
not weaken the worker ceiling.

## Recovery drill

`python -m ghsci.tools.network_deployment_gate recovery-drill --timeout 8`
hard-killed a disposable parent with `SIGKILL`. The child used the production
`_install_parent_death_watch` implementation and exited on pipe EOF:

- verdict: pass;
- parent exit code: -9;
- orphaned worker: false;
- elapsed: 0.987 seconds.

## Exit criteria

Phase 6 can move from NO-GO to GO only when:

1. the same preflight reports at least 20 GiB free on the deployment data volume;
2. a representative columnar apply completes below both hard budgets;
3. a legacy-forced retry proves rollback artifact separation;
4. the live systemd/storage recovery drill in the runbook passes;
5. canary telemetry remains clean for the agreed observation window.

The legacy XML backend must not be removed before all five conditions hold.

## Software verification

- complete unit suite: 2,033 passed;
- complete contract suite: 701 passed;
- focused preflight and parent-death suite: 15 passed;
- strict mypy for the qualification tool: passed;
- targeted Ruff, formatting, and whitespace checks: passed.
