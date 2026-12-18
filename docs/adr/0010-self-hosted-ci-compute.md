# 10. CI compute is self-hosted, and the deploy gate does not depend on CI

- **Status:** Superseded by [ADR 0029](0029-ci-on-github-hosted-runners.md)
  (CI on GitHub-hosted runners once the repository is public). Decision 2, that
  the deploy gate does not depend on CI availability, stands in ADR 0013.
- **Date:** 2026-09-08
- **Deciders:** Rossano (owner)
- **Related:** ADR 0006 (production readiness), `docs/DEPLOY.md` (runner
  provisioning), `.github/workflows/ci.yml`, `deploy/release.sh`

## Context

Since 2026-08-24 every job on a GitHub-**hosted** runner fails in 2–4 seconds
with an empty step list and `runner: ""`. The annotation is a billing one, not a
code one. Hosted minutes are not going to be funded — that is a settled
constraint, not a problem to solve — so a design that assumes them is a design
that does not run.

Two distinct failures follow from that, and they are worth separating because
only one of them is about CI:

1. **No verification.** Nothing runs the test suite on a branch. Three defects
   reached `main` unnoticed: two `ruff I001` violations (#379), a template
   preview stale against its own template, and a keyword-only signature change
   in #380 whose test caller was never updated. None is subtle; all three are
   caught by `make lint type-check test-fast` in under two minutes.

2. **The deploy gate failed open.** `deploy.yml` gates the automatic path on
   `workflow_run: CI success`. With CI unable to run, that condition is
   permanently false and every automatic deploy concludes *skipped* — while
   `workflow_dispatch`, the path an operator reaches for precisely when the
   automatic one is stuck, bypasses the condition by construction. The only
   deploy route that worked was the one with no gate on it.

The second is the more serious of the two, and it is not a CI problem. A safety
property that is implemented as a condition on another workflow inherits that
workflow's availability. It was off exactly when it was needed.

Meanwhile the project already owns CI-capable compute and already uses it: the
`[self-hosted, ghsci]` runner on the hpc4ai box ran a 22-minute deploy job on
2026-09-08 while every `ubuntu-latest` job in the same repository was refused.
GitHub meters hosted runners; self-hosted runners are unmetered, on private
repositories included. The capability was never missing, only unused for CI.

## Decision

**1. CI executes on self-hosted runners. GitHub keeps the control plane.**
Pull requests, required checks, `workflow_run` and the Actions UI are worth
keeping; only the compute moves. This is the ordinary answer for an
organisation with its own hardware, not a workaround.

**2. Runner selection is a repository variable, not an edit.**
Every hosted job now reads:

```yaml
runs-on: ${{ fromJSON(vars.CI_RUNNER_LABELS || '["ubuntu-latest"]') }}
```

Setting `CI_RUNNER_LABELS` to `["self-hosted","ghsci-ci"]` moves all 14 jobs;
unsetting it moves them back. The fallback means this commit changes no
behaviour on its own, and a bad runner is one variable away from being reverted
rather than a revert commit away.

**3. CI and deploy are separate privilege tiers with separate labels.**
*Amended by [ADR 0013](0013-pull-deploy-promoted-ref.md) (2026-10-09): a
label selects a runner but restricts no one, so the deploy runner is gone and
production pulls its deploys. CI keeps its own unprivileged user.*

The existing `ghsci` runner holds scoped `sudo` for `systemctl` and is the
identity that can switch a release. CI runs branch code — for any collaborator,
on any branch — and must never land there. CI gets its own label
(`ghsci-ci`), its own unprivileged user, no sudoers entry, and no access to
the deploy secrets. This is the one property of this ADR that must not be
traded away for convenience: merging the two tiers turns every PR into a
remote-code-execution path onto the production host.

**4. The release gate lives in `release.sh`, not in a workflow condition.**
`deploy/release.sh` runs `make lint type-check test-fast` against a copy of the
candidate, in a throwaway venv, before the wheel or the frontend is built and
long before `switch.sh` is reached. Both deploy paths — automatic and manual —
pass through it, because both build a release.

This is the architectural correction, and it is deliberately independent of
everything above: **the deploy stays gated even if CI is unavailable again**,
because the gate no longer runs at the CI provider. The `workflow_run` condition
in `deploy.yml` is retained for *ordering*, so main does not deploy while its
checks are still running; it is no longer load-bearing for correctness.

## Consequences

**What improves.** Verification returns at no cost. The automatic deploy path
becomes reachable again, so merges to `main` ship without a manual dispatch. The
deploy gate becomes provider-independent, which is a property the pipeline never
had — not even before the billing failure.

**What this costs.** CI load lands on hardware that also serves production, so
contention is now a real consideration rather than someone else's problem. Two
constraints have to be satisfied before `CI_RUNNER_LABELS` is set, and neither
is optional:

- **A Postgres for the `indicator-perf` postgres leg** — *not* a container
  runtime. This ADR originally named Docker here, and that was wrong. Service
  containers require the runner user to be in the `docker` group, which is
  root-equivalent: `docker run -v /:/host` reads and writes the whole
  filesystem as root. On a host that also serves production that hands every
  pull request the deploy user's keys, `/opt/ghsci/.env` and the databases —
  giving back through the side door exactly the separation decision 3 exists to
  create. Docker is therefore **rejected on the production host**, not pending.

  What the job actually needs is a DSN: it certifies the Postgres storage
  adapter, so it needs a live Postgres, and `services:` was only ever one way
  to conjure one. A repository variable `GHSCI_CI_POSTGRES_DSN` supplies it — a variable and
  not a secret, because `jobs.<job_id>.services` has no access to the `secrets`
  context, so it carries no password and the runner authenticates from a local
  `~/.pgpass`. The workflow falls
  back to the service container when that secret is unset, so `ubuntu-latest`
  is unaffected. The DSN is expected to be loopback, which keeps it a contract
  every runner satisfies locally rather than the address of one machine.

  Isolation is a dedicated role and database, not a shared one: CI must not
  share a database with anything that matters.
- **Disk headroom.** The box was last measured at 92% full. Pip caches, npm
  caches, checkouts and container images are not free, and a full disk takes
  production down with it, not just CI. A quota on the CI user's tree is the
  minimum; a separate volume is better.

If either cannot be met on the production host, the CI runner belongs on a
different machine. Nothing in this decision requires the two runners to be on
the same box — only that they are distinct identities.

**Security.** The repository is private and has no forks, so the classic
"fork PR runs on your infrastructure" attack does not apply today. That is a
property of the current repository, not of the design, and it is exactly the
property that changes silently if the repository is ever made public. The
unprivileged CI user and the label split are what make that change survivable.

**What is deliberately not done.** No ephemeral-runner controller (ARC,
Kubernetes) — one machine does not justify a control plane. No migration off
GitHub. No job containerisation beyond the existing `services:` usage; a runner
user with a clean workspace is enough at this scale, and `container:` per job is
the next step if state leakage between runs ever shows up in a failure.

## Alternatives considered

**Fund hosted minutes.** Out of scope by decision, and it would leave failure
mode (2) in place regardless: the gate would still be a condition on another
workflow's availability.

**Move to another forge (Forgejo/Gitea Actions, GitLab CI).** Solves compute,
and both are credible self-hosted CI systems. Rejected as disproportionate: it
migrates issues, pull requests, review history and every workflow file to solve
a problem that a runner registration solves, and it trades a metered dependency
for an operational one — a forge is now a service *this project* has to keep up.

**Drop server-side CI; rely on the pre-commit hook and local `make`.** Rejected.
The hook covers Python only — nothing runs `prettier` over `svelte/` — and a
local gate is unenforceable by construction: it verifies what the author chose
to run, on the author's machine. The three defects above reached `main` under
exactly that regime.

**Gate the deploy on a longer timeout / manual verification instead.** Rejected:
it makes correctness a matter of operator discipline during the one activity —
shipping — where discipline is least available.

## Amendment — 2026-10-05: CI is the only code gate

Decision 4 is **superseded**. Measured over 2–5 October, merge to production
took 27–45 minutes, and most of it was the same checks run twice: CI ran Tier
1–3, then `release.sh` ran lint, type-check, Tier 1–3 and the frontend's
check/lint/vitest again — about 11.5 of the deploy's 14 minutes. Decision 4's
premise was that CI might be unavailable while deploy was not; with both
runners on the same box, that is no longer a state worth designing for, and a
gate that runs twice is a cost paid on every merge.

**Now:** the route is one workflow. `ci.yml`'s `deploy` job runs on `main`
after every check in the same run has passed and hands `deploy.sh` that run's
commit; `deploy.sh` ships `main`'s HEAD only if it is that commit. (`deploy.yml`
and its `workflow_run` chaining are gone: `workflow_run` exists to grant a second
workflow secrets the first must not have, which a private repository with no
forks and a deploy that uses no secrets does not need. Runs on `main` are never
cancelled, so a deploy is never killed mid-switch.) No verdict fails
CLOSED — the property decision 4 was protecting, kept without the duplicate run:
if CI cannot run, nothing ships. `release.sh` runs no tests; it verifies only the
artifact (locked install, wheel self-sufficiency, smoke test), which CI never
sees. The frontend and deploy-config checks moved into `ci.yml`, so the one
verdict covers them; before this, deploy waited for neither.

**What made that safe.** #480: the gate on the deploy box caught a bug CI had
passed, because CI's persistent `~/.duckdb` already held what the code forgot to
install. So CI's python job now installs the hash-locked pins into a fresh venv
and runs with an empty `HOME` — colder than the gate it replaces.

**Runners.** One CI runner ran every job in sequence. There are now three
(`ghsci-ci-1..3`, same unprivileged user), each in a top-level `ci.slice` with
`CPUWeight=20` against production's 100 and `OOMScoreAdjust=500`, with temp files
on the big volume (`deploy/install-ci-runner.sh`). Timing judgements left the PR
path for that reason — a ratio measured beside two other runners measures them —
and the PR timing gate had in any case never run on the self-hosted runner.
Indicator timing is nightly's; PRs keep the machine-independent correctness half.

## Amendment — 2026-10-08: no automatic timing gate; CI uses the host's Node

**Timing.** The nightly indicator-timing gate is removed. It compared wall time
with the previous night on this shared box and failed at 2.26× on contention
alone, the noise the 2026-10-05 amendment already predicted for PRs. Every
other red in nightly was then ignored along with it. Correctness at city scale
stays certified on every PR that can affect it (`indicator-cert.yml`, below).
Timing is measured deliberately, when a change means to move it, with
`make test-perf-certify-compare` (docs/architecture/BENCHMARKS.md).

**Node.** CI uses the host's Node instead of `actions/setup-node`: CI runs on the
machine that builds the release, so it now tests the binary that ships.

**Certification only where it can fail.** The city-scale indicator
certification moved to `indicator-cert.yml`, and runs on a pull request only if
the PR changes its execution path: indicators, orchestration, storage and
migrations, spatial, catalog, settings, the server-edition adapter, `tests/perf`
or the dependency locks. It was the most expensive check CI ran (about 585
runner-minutes a week) and never failed in about 80 runs. Over the month to
2026-10-08, 98 of 158 commits could not have affected it.

## Amendment — 2026-10-08: four runners, and what the box actually had

**Correction.** The 2026-10-05 paragraph above described the runners as installed. They were
not: on 2026-10-08 the box still had the original single runner, `ghsci-ci` in
`/opt/actions-runner-ci`, in `system.slice` at production's CPU weight, with no memory cap
and its temp files, caches and home on the root disk (95% full). No `ci.slice` existed.

**Now.** Four runners, `ghsci-ci-1..4`, all as the unprivileged `ghsci-ci` user, in
`/mnt/work/ghsci-ci/runner-N`. Each runs in `ci.slice` (`CPUWeight=20`, `MemoryHigh=32G`,
`MemoryMax=40G`, `TasksMax=8192`, all runners together; the box has 90 GB, Postgres holds
about 14), with `OOMScoreAdjust=500`, its own `TMPDIR`, `HOME=/mnt/work/ghsci-ci/home` (npm,
pip and Playwright caches off the root disk) and `PYTEST_XDIST_AUTO_NUM_WORKERS=8`.
CI's Postgres role is capped at 48 connections out of 100.

**What the slice does not cover.** CI's queries run in Postgres's own service, at
production's priority. The connection cap bounds them.

**Measured at the cut-over** (12 minutes, every 15 s, with all four new runners and the old
one busy):
- production's `/api/v1/health` answered in a median 59 ms, the same as idle (58 ms); the
  slowest answer was 365 ms (idle: 413 ms);
- `ci.slice` peaked at 14.4 GB and CI at 21 Postgres connections;
- the root disk stayed at 10–12 GB free;
- the load average peaked at 67 on 16 cores. Production kept its share; CI's own jobs slow
  down under that contention (a frontend job took 12 minutes instead of 9).

## Amendment — 2026-10-28: certification by cadence

The four runners were 94% busy over a day (5,393 runner-minutes), and indicator
certification was a fifth of it (~1,080): two cells on every push to a PR that
touched its paths, the Postgres one 9–12 minutes, and both queued on one
host-wide lock, so a DuckDB job held a runner idle while another PR certified
Postgres. It failed in none of about 280 runs. It now runs at two cadences:

- **Pull requests** that change its execution path certify the embedded edition
  (about 2.5 minutes). The indicator math is the same in both editions, so a
  formula regression still fails before merge. A dependency bump alone no longer
  triggers it.
- **Nightly on main, and by hand on any branch**, both editions and the
  write-path scaling contracts. A red run on main opens an ops alert. Adapter bugs
  in the server edition also fail Tier 3's Postgres legs on every backend change.

Only the Postgres cell takes the lock: the DuckDB fixture is a file in the job's
own workspace.
