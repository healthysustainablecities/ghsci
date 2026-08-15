# Rome columnar street-network Phase 5B — deployment envelope

Date: 2026-08-15

Decision: **PASS — operational controls implemented; live-host drill required at deployment**

## Basis

Phase 5A certified the table-native Rome path at 3,191 MiB maximum RSS while
preserving all scientific hashes. A subsequent complete Rome local run reached
6,635,438,080 bytes (6.18 GiB), just above the original 6 GiB guard. The default
was therefore doubled to a 12 GiB per-worker process-tree ceiling, providing
1.94× headroom over the observed end-to-end peak. Phase 5B also reserves 2 GiB
for the API/OS and caps new scratch allocation at 20 GiB. The effective
concurrent worker count is derived from installed RAM and never exceeds the
operator cap.

## Controls delivered

- Parent-enforced RSS and allocated-scratch budgets, including descendants.
- Resource-specific durable failure reasons and TERM→KILL escalation.
- Deterministic SHA-256 project canaries and box-wide emergency rollback.
- Admin-only, DuckDB-independent capacity/heartbeat/resource telemetry.
- Deployment sizing, alert, rollback, and disaster-recovery runbook.

## Automated acceptance

- Capacity math covers disabled, insufficient-host, and stricter-RAM cases.
- Filesystem measurement ignores symlinks and counts nested allocated blocks.
- An over-budget fake worker is proven to receive TERM then KILL and retain the
  resource-specific reason.
- Canary 0/100 boundaries, explicit override, configured mode, and stable
  assignment are proven.
- Route-policy coverage proves the new endpoint remains system-admin-only.

Final verification:

- complete unit suite: 2,022 passed;
- complete contract suite: 701 passed;
- focused endpoint/auth/operations suite: 73 passed;
- strict mypy across all affected source modules: passed;
- targeted Ruff and formatting checks: passed;
- OpenAPI contract and generated frontend types: regenerated and parity-tested.

The live API-death and production-disk drill is intentionally not fabricated in
CI: it must be performed against the actual systemd/data-volume deployment using
`docs/runbooks/network-pipeline-operations.md` before real-user cutover.
