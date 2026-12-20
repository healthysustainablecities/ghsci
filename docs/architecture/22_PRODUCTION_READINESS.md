# Production readiness contract

**Status:** Accepted phase-0 contract — 2026-08-11

**Decision:** [ADR 0006](../adr/0006-production-readiness-program.md)

**Extends:** [21_MULTI_USER.md](21_MULTI_USER.md); where they differ for rollout,
this document owns the readiness gate and document 21 continues to own the shipped
identity and ownership design.

This is an executable release contract, not a feature wish list. Each control has
an owner, evidence and a gate. A control is not complete because a route or button
exists; it is complete when bypass, concurrency, failure and recovery tests prove
the stated invariant and the operator can recover it from the runbook.

## 1. Deployment classes

| Property | Controlled pilot | Resilient production |
|---|---|---|
| Audience | Named, invited institutional users | Larger or availability-sensitive audience |
| Capacity | 5–20 registered; 5–10 active; 2–3 applies | Established by load/capacity test |
| API topology | One host, one uvicorn worker | Multiple stateless API replicas |
| Availability target | 99.5% monthly, announced maintenance excluded | 99.9% or contract-specific |
| Recovery target | RPO ≤ 1 h; RTO ≤ 4 h | Measured and contract-specific |
| Admin factor | TOTP required; two active admins | Phishing-resistant option required; TOTP fallback |
| Admission | Durable per-user quotas + fair queue | Distributed quota/admission authority |
| Audit | Durable append-only ledger + protected export | Centralized monitored and tamper-evident |
| Failover | Restore on the operated host | Automated or rehearsed replica/control-plane failover |

The pilot values are ceilings, not autoscaling targets. Crossing one is a capacity
review and potentially an ADR 0005 revisit.

## 2. Protected assets and adversaries

### Assets

- account credentials, authenticators, sessions and OAuth links;
- project configurations, uploads, analytical databases, results and artifacts;
- ownership, workflow and deletion/transfer ledgers;
- administrator authority and recovery paths;
- audit history, backups, encryption keys and deployment sentinel;
- host availability: disk, memory, CPU, database admission and worker slots.

### Threat actors and failure modes

| Actor/failure | Required defence |
|---|---|
| Anonymous credential attacker | Durable account/source throttling plus an independent edge limit |
| Malicious or compromised member | Owner isolation, cumulative quotas, fair scheduling, bounded expensive work |
| Stolen member session | Server-side revocation, expiry and identity-bound client-state clearing |
| Stolen/walk-away admin session | Step-up authentication for sensitive and catastrophic operations |
| Compromised administrator | Least privilege, attributable audit, last-admin rules and optional dual control |
| Lost admin authenticator | Safe peer-assisted reset and an offline last-admin recovery command |
| Insider/operator mistake | Typed confirmation, durable operations, backups, restore drills and separation of duties |
| Process/host crash | Atomic reservation/operation ledgers, reconciliation and bounded recovery objectives |
| Disk exhaustion | Reservations, quotas, alerts, cleanup and tested full-disk failure behaviour |
| Audit sink failure/tampering | Append-only records, delivery health and protected off-host copies |

## 3. Non-negotiable invariants

The following become structural or behavioral tests as their owning phase lands:

1. Every API operation has exactly one authorization policy and every sensitive
   mutation has an explicit assurance policy.
2. No browser confirmation is an authorization boundary; direct HTTP requests
   face the same recent-MFA and confirmation requirements.
3. A stale administrator session cannot mutate roles/status, recover credentials,
   export identities, transfer ownership, delete users or mutate global state.
4. No account can exceed a cumulative resource limit through concurrent requests;
   admission uses atomic reserve/commit/release semantics.
5. One account cannot monopolize every workflow slot while another has runnable
   work within quota.
6. Every privileged mutation records the true initiating actor, effective actor,
   target, action, outcome, request/operation id and authentication assurance.
7. Losing an administrator authenticator never requires exposing project APIs
   without authorization.
8. Authentication throttling does not disappear when the API process restarts.
9. Identity changes clear all account-scoped browser state before another user can
   observe it.
10. A backup is not valid evidence until an automated integrity check and a
    periodic end-to-end restore drill succeed.
11. No process-local lock, counter, lease or event bus remains correctness-critical
    once more than one API replica is admitted.
12. Secret material never appears in application, access or audit logs.

## 4. Delivery phases and evidence

| Phase | Scope | Required evidence | Gate |
|---|---|---|---|
| 1 | Sensitivity-aware admin authorization; destructive-operation hardening | Structural route-policy tests; stale/fresh MFA E2E; direct reset confirmation tests; rollback-safe migration | Pilot blocker |
| 2 | Administrator authenticator lifecycle; safe recovery; WebAuthn foundation | Lost-factor and last-admin drills; session revocation tests; replay/origin/challenge tests | Recovery is pilot blocker; WebAuthn is production blocker |
| 3 | Atomic quotas; durable/edge throttling; fair workflow scheduling | Concurrent oversubscription tests; real-nginx tests; restart tests; starvation/load tests | Pilot blocker |
| 4 | Durable audit; metrics, alerts and incident runbooks | Full privileged-route audit coverage; actor-attribution tests; sink-failure alert; protected export | Pilot blocker |
| 5 | Keyset-paged admin APIs; accurate identity methods; permission RBAC | 50k-account test; transfer-target search; permission matrix; privilege-escalation tests | Production blocker; scalable admin subset before >5k users |
| 6 | Multi-replica control plane and durable worker coordination | Replica failover, fencing, queue recovery, migration and rollback tests | Resilient-production blocker |
| 7 | Security assurance and staged rollout | SAST/DAST/dependency/SBOM gates; restore/load tests; independent penetration report and remediations | Final gate |

## 5. Pilot release gate

All statements below require linked evidence in the release checklist:

- [ ] Phase 1 sensitive-action controls are complete.
- [ ] Safe administrator MFA recovery is rehearsed; at least two active admins exist.
- [ ] Per-user storage/project/workflow quotas are enforced atomically.
- [ ] Workflow admission is fair across users.
- [ ] Real nginx rate limiting and trusted-client-IP behavior are tested. (Today the
      deploy has no nginx `limit_req`; the in-process quotas are the only layer, and
      they key an IPv6 client on its /64.)
- [ ] Every privileged mutation is durably and correctly audited.
- [ ] Authentication, ownership and cross-user browser-state suites pass against
      the production artifact.
- [ ] Encrypted off-host backups are current and an end-to-end restore meets RPO/RTO.
      *Mechanism shipped, not yet provisioned:* pgBackRest (Postgres, WAL
      continuously), Litestream (identity) and rclone (grid files) to an encrypted
      off-host store, a
      pre-switch snapshot for releases with migrations, and the restore drill
      (`deploy/restore_drill.py`) — [DEPLOY.md, Off-host backups](../DEPLOY.md#off-host-backups).
      Evidence: `/var/lib/ghsci-backup/drills/latest.json` with `"status": "pass"`,
      whose `rpo` and `rto` blocks are the measured values; `make backup-status`
      green.
- [ ] Alerts reach an accountable on-call contact; incident and recovery runbooks
      were exercised.
      *Mechanism shipped, not yet configured:* a dead man's switch (liveness, ops
      and frontend heartbeats to a healthchecks.io-compatible service), a probe
      from a second host, and GitHub-side routing of `ops-alert` issues —
      [DEPLOY.md, Alerting](../DEPLOY.md#alerting). Evidence: the four-step
      verification there, with the times the notifications arrived.
- [ ] Capacity testing supports the declared pilot envelope with at least 30%
      memory and disk headroom at the tested peak.
- [ ] Privacy notice, retention schedule and account/project deletion behavior have
      an accountable owner.

Failure of one item means the deployment stays in bootstrap/maintenance mode or
the audience remains below the gate already achieved.

## 6. Resilient-production gate

In addition to the pilot gate:

- [ ] Administrators can use phishing-resistant WebAuthn authentication.
- [ ] Permission-based RBAC and separation of duties are enforced server-side.
- [ ] API and control-plane failover meet the declared SLO/RPO/RTO.
- [ ] Rate limits, quotas, leases, maintenance and cancellation remain correct
      across replicas and restarts.
- [ ] No API replica directly contends for unsupported cross-process DuckDB writes.
- [ ] Audit data is centrally monitored and tamper-evident.
- [ ] Load and fault-injection tests cover the expected production peak.
- [ ] An independent penetration test has no unresolved critical/high findings;
      accepted medium risks have named owners and deadlines.

## 7. Measurement and rollback

Each phase must define before merge:

- schema forward migration and rollback/restore boundary;
- feature activation mode (dark, shadow, enforced);
- success and failure metrics;
- alert thresholds and accountable responder;
- concurrency and crash-recovery tests;
- documentation and operator rehearsal;
- explicit files staged for the phase so unrelated work is never swept into its
  commit.

Security controls roll out **dark → shadow → enforced** when observation is safe.
Authorization and secret-handling fixes do not use shadow mode: a known bypass is
closed immediately and verified before exposure.
## 8. Initial operational thresholds

These are conservative starting points and are tuned only from measurements:

| Signal | Warning | Stop/admission action |
|---|---:|---:|
| Host down, or the API wedged | — | the liveness heartbeat stops or fails: pages within 5 min |
| Readiness (`/api/v1/ready`) failing | each failure logged | 15 min without a success pages operator |
| Managed disk used | 70% | 85% pages operator (blocking new uploads/workflows is not yet implemented) |
| Host memory in use | 85% | 95% pages operator |
| Memory pressure (PSI `full avg60`) | 2% | 10% pages operator |
| TLS certificate served | 21 days left | 7 days left pages operator |
| Recovery point age (newest WAL proven off host) | 1 h (the RPO) | 2 h pages operator; a release with migrations does not switch while its snapshot fails |
| Base backup age (newest full/differential) | 26 h | 50 h pages operator |
| Grid files copy age (newest off-host copy) | 1 h | 2 h pages operator |
| Identity snapshot age (local, hourly) | 2 h | 4 h pages operator |
| Audit export lag | 5 min | 30 min pages operator |
| Oldest runnable workflow | 10 min | 30 min pages operator |
| API memory | 70% host RAM | 85% drains new expensive work |
| Failed admin MFA | 5/account/15 min | durable backoff + alert on distributed pattern |
| Restore drill age | 30 days | 45 days pages operator; a failed drill pages at once |

**What is implemented.** The host, readiness, disk, memory, certificate, backup
and drill rows are judged every 30 s by `ghsci-watchdog.sh`. Backup freshness is
read from the stamps the backup units write after a successful run, with
thresholds shared with `deploy/backup_config.py` (a test holds them equal). A
warning is logged to journald (`ghsci-ops`, `daemon.warning`) at most hourly, a
page (`daemon.err`) at most every five minutes. **"Pages operator" means the ops
heartbeat fails** and the heartbeat service notifies its integrations. Host down
means the liveness pings stop (period 1 min, grace 3 min). Both are configured
outside the repository ([DEPLOY.md, Alerting](../DEPLOY.md#alerting)). Backups
that are not configured at all are a warning, not silence. The audit,
workflow-age, API-memory and MFA rows are not judged by the watchdog yet. "Blocks release promotion" for a
stale drill is deliberately **not** automated: it would turn a monitoring gap
into a deploy outage. A stale drill pages, and a person decides. The "blocks
risky maintenance" action is the pre-switch snapshot: a release with new
migrations does not switch while its backup fails, and one with destructive
migrations waits for `deploy.sh --approve-destructive <sha>`.

Threshold enforcement must fail safe without turning a monitoring outage into a
global data-loss operation. Emergency overrides are explicit, time-bounded and
audited.
