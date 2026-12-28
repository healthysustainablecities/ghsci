# 13. The box pulls a promoted ref; privilege is enforced by the host, not by runner labels

- **Status:** Accepted — 2026-10-09. The box has deployed by pulling since
  2026-10-09; the deploy runner, its sudoers file, `logs.yml` and
  `maintenance.yml` are removed.
- **Deciders:** Rossano (owner)
- **Amends:** ADR 0010, decision 3 ("CI and deploy are separate privilege tiers
  with separate labels")
- **Related:** `deploy/deploy.sh` (pull mode), `deploy/systemd/ghsci-deploy.*`,
  `.github/workflows/ci.yml` (`promote`), `docs/DEPLOY.md`

## Context

ADR 0010 separated CI from deploy by giving them different runner labels. A label
only *selects* a runner; it does not restrict who may select it. Any workflow on
any branch can say `runs-on: [self-hosted, ghsci]`, and that runner's user holds
sudo rules that are root-equivalent by their own admission
(`deploy/sudoers/ghsci-deploy`): it writes unit files and installs them as root.
So every one of the repository's writers could run code as root on the
production host by pushing a branch.

On GitHub Free, a private repository has no environments, no protected branches
and no runner groups with which to fence that runner off. A design that needs
them does not apply here.

## Decision

**Production pulls; GitHub pushes nothing to the box.** This is the OpenGitOps
(CNCF) model:

- The desired state is declarative, versioned and immutable: a `production` ref
  that only fast-forwards.
- It is pulled automatically and continuously reconciled by a timer on the box.

1. **Promote.** `ci.yml`'s `promote` job fast-forwards `refs/heads/production`
   to the commit its run verified, after `python`, `contract` and both `frontend-*`
   jobs pass (the deploy-config checks ride in `contract`), on `main` only. It never forces, so a re-run of an old run cannot move
   it back. Pushes made with `GITHUB_TOKEN` trigger no workflows.
2. **Converge.** `ghsci-deploy.timer` runs `deploy.sh` every minute as root.
   - It fetches `main` and `production` into its own mirror with a read-only
     deploy key.
   - It ships the target only if it is on `main` and ahead of what is live.
   - It never retries a commit it already finished or failed.
   - It repairs anything a killed deploy left behind.
3. **Least privilege on the box.**
   - Root runs only system binaries and the scripts it extracted itself from
     the commit. *Corrected 2026-12-28: until then `switch.sh` ran the
     release's own Python as root and installed units, nginx config and deploy
     scripts from the release the service user had built. It now takes them from
     root's mirror, and root reads only the manifest from a release.*
   - Builds run as the service user.
   - No identity on the box is reachable from GitHub.
4. **People stay in charge.** `deploy.sh <sha>` deploys any commit on `main`;
   a rollback is just an older commit. It pauses the timer until someone
   resumes it, so automation cannot undo a human decision.

## Consequences

- **Removed:** the deploy runner, the sudoers file, the `workflow_dispatch`
  deploy route, `logs.yml` and `maintenance.yml`. Their operations become SSH
  commands on the box (`docs/DEPLOY.md`).
- **Deploy outcome is no longer a GitHub job status.** It is visible on the box
  (`journalctl -u ghsci-deploy`). From outside, it shows as the public
  `/api/v1/health` `code_version` matching the `production` ref; the ops-status
  check alerts when they disagree.
- **Not solved:** anyone who can push `main` or `production` can deploy. Only
  required checks and a protected `production` ref close that, which needs the
  Team plan. CI still shares the host with production (no second VM).
  *Amended 2026-10-25 (plan SEC-2): once its trust store is provisioned,
  `deploy.sh` ships only commits a trusted key signed, GitHub's web-flow key for
  every merged pull request, so a push alone no longer deploys (DEPLOY.md,
  "Signed deploys"). A merge with a red check still needs the Team plan to stop.*

## Alternatives considered

- **Keep the deploy runner and harden around it.** No runner restriction exists
  on Free, so the branch-workflow path to root stays open.
- **A GitHub App reading CI results through the API.** It adds a private key on
  the box, token minting and an API client. On Free it buys no security, since
  writers can push `main` anyway.
- **Ship CI's frontend build as an artifact.** The CI runner is persistent and
  runs every PR's code, so it is not a trusted builder. The box builds from
  `main` with the same host Node that CI tests with.
