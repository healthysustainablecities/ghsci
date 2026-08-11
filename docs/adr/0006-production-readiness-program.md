# 6. Production readiness is a gated security and reliability programme

- **Status:** Accepted — 2026-08-11
- **Date:** 2026-08-11
- **Deciders:** Rossano (owner)
- **Specification:** `docs/architecture/22_PRODUCTION_READINESS.md`
- **Related:** ADR 0003 (durable workflows), ADR 0004 (multi-user identity),
  ADR 0005 (single-worker operating envelope)

## Context

GHSCI now has an invite-only multi-user identity layer, owner-scoped projects and
an administration console. An adversarial review found that the isolation core is
strong, but that deploying to real users still requires a coherent set of
security, abuse-resistance and operational controls. Fixing those findings as
unrelated patches would leave no durable answer to the more important question:
what evidence makes a release safe to expose to people and their data?

The current storage architecture deliberately supports one API process. Replacing
it is a materially larger project than hardening the first real-user deployment.
Conflating those goals would either delay all real-user feedback until a platform
rewrite completes or pretend that one process is highly available.

## Decision

Production readiness is delivered through **two explicit release gates**:

1. **Controlled pilot:** invite-only, one institutionally operated host, 5–20
   registered users, 5–10 simultaneously active users and at most three concurrent
   applies. It may retain the single-worker API only after every pilot blocker in
   the specification is closed.
2. **Resilient production:** multiple API replicas, a concurrency-safe durable
   control plane, distributed admission and worker coordination, phishing-resistant
   administrator authentication and tested failover. It is a separate gate and may
   not inherit the word "highly available" from the pilot.

Every phase is committed and reviewed independently. A phase is complete only when
its implementation, migrations, tests, operating documentation and rollback story
land together. Later phases may refine this ADR through an explicit addendum; they
must not silently weaken an invariant in the specification.

## Pilot decisions

- Authentication remains invite-only and same-origin.
- The pilot stays on one host and one uvicorn worker, consistent with ADR 0005.
- There must be at least two active administrators before cutover.
- Administrators use TOTP initially; a phishing-resistant WebAuthn option is a
  resilient-production requirement and should be added without replacing TOTP
  recovery until field experience proves the migration.
- Sensitive administrator mutations require recent MFA. Catastrophic system
  operations use a stricter freshness window than ordinary administration.
- Per-account cumulative quotas and fair workflow admission are enforcement, not
  dashboard advice.
- Security audit records are attributable and durable; journald remains an
  operational log, not the sole audit authority.
- The default pilot SLO is 99.5% monthly API availability, excluding announced
  maintenance. Target RPO is one hour and target RTO is four hours. These values
  are promises only after monitoring and restore drills measure them.

## Consequences

- The existing single-worker architecture is not represented as state of the art
  availability. It is an explicitly bounded pilot topology.
- Catastrophic operations, account recovery, resource accounting and auditability
  become correctness concerns with structural tests, not optional UI behaviour.
- Phase sequencing follows risk: authorization and recovery first; abuse controls
  and audit next; administration scale and RBAC after the pilot blockers; topology
  migration before the resilient-production gate.
- A release can pass all ordinary tests and still be refused by the readiness gate
  when operational evidence (restore drill, edge-rate-limit test, monitoring or
  incident runbook) is missing.

## Revisit conditions

Revisit the pilot topology immediately if any of the following becomes true:

- more than 20 registered or 10 simultaneously active users are expected;
- the service becomes open-registration or broadly public;
- contractual availability exceeds the pilot SLO;
- regulated or sensitive personal data is introduced;
- a second API process, a worker fleet or cross-host execution is required;
- queue or database measurements exceed the thresholds in the specification.
