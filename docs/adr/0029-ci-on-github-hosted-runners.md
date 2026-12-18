# 29. CI runs on GitHub-hosted runners, in a public repository

- **Status:** Accepted — 2026-12-18. Takes effect when the repository is made
  public; until then CI stays on the self-hosted runners.
- **Deciders:** Rossano (owner)
- **Supersedes:** ADR 0010 (self-hosted CI compute)
- **Related:** ADR 0013 (pull deploy), `docs/DEPLOY.md` ("CI runs on
  GitHub-hosted runners"), `.github/actions/postgres`

## Context

ADR 0010 put CI on the production VM because hosted minutes on a private
repository were not funded. That held, and it cost the box:

- CI took about 2,040 runner-minutes in 9 days (2026-12-04 to 12-18), all on the
  16-vCPU / 64 GB VM that also serves production and runs city-scale pipelines
  (London: ~10 GiB per worker, ~27 minutes of indicator computation).
- A CI run took 17–21 minutes (median), and 36–41 minutes at p90.
- Wall-time measurements on the box measured contention, so the nightly timing
  gate was deleted.
- Four runners, `ci.slice`, a CI database inside production's Postgres cluster,
  host-installed toolchains, and a long DEPLOY.md section existed only to run CI
  there safely.

Public repositories get standard GitHub-hosted runners without a minute cap
(4 vCPU / 16 GB, up to 20 concurrent jobs on Free). Private ones draw from the
organization's Free allowance (2,000 minutes a month at $0.006 a minute past
it), which CI would exhaust in about nine days.

## Decision

1. **The repository becomes public, and every job runs on `ubuntu-latest`.**
   No workflow names a self-hosted runner, or a variable that could select one:
   in a public repository a fork's pull request runs on whatever machine the
   runner lives on. `tests/unit/test_deploy_ships_only_verified.py` asserts it.
2. **Each job sets up what it needs.** Postgres + PostGIS from PGDG in a
   throwaway cluster (`.github/actions/postgres`, the major production runs),
   Node from `actions/setup-node` (the box's major), Chromium with its system
   libraries. No CI state lives on the box.
3. **The deploy path is unchanged.** `promote` fast-forwards `production`; the
   box pulls it (ADR 0013). Nothing on GitHub reaches the box.

## Consequences

- The production VM serves production only. The four runners, `ci.slice`, the
  `ghsci-ci` user, `deploy/install-ci-runner.sh` and the `ghsci_cert` database
  go (DEPLOY.md lists the box steps).
- CI now tests the same Node *major* as the box, not the identical binary.
  Moving the box's Node or Postgres major means moving CI's in the same change.
- Every CI job starts cold (no tool cache, no mypy cache between runs).
- Going public is not reversible in practice: forks and clones remain. The
  repository needs a licence (MIT, as the legacy `global-indicators`) and
  attribution for its bundled data before the switch.
- Outside contributors' pull requests run only after a maintainer approves them
  (repository Actions setting), so a fork cannot spend runner time unasked.
