# Security policy

## Reporting a vulnerability

Email **rossano.schifanella@unito.it** with `[security]` at the start of the subject.
This is the maintainers' address, the one the app's **Help → Report a problem** writes
to. Please do not open a GitHub issue or a beta report for it: both are visible to
everyone with access to the repository.

Include what you can of:

- what an attacker could do, and what they need first (an account, a network position,
  a crafted file);
- the steps, request or file that shows it, and the build it was seen on (the
  `code_version` at `/api/v1/health`, or the footer of a report);
- whether it is already public.

We aim to acknowledge a report within five working days and to agree a disclosure date
with you once it is fixed. GitHub's private vulnerability reporting is not available
while the repository is private; when it is public, that form becomes the preferred
channel.

## What is in scope

The application in this repository (the API, the web app, the analysis pipeline and its
reports) and the deployment scripts under `deploy/`. Data sources the app reads
(OpenStreetMap, GHSL, GTFS feeds) are reported to their publishers, unless the app's
handling of them is the problem.

Supported: what `main` and the production branch carry. Older releases are not patched;
the fix ships in the next build.

## What the build checks

On every push (`.github/workflows/ci.yml`):

- every Python lock against known vulnerabilities, with expiring exceptions
  (`make audit`, `.github/vulnerability-allowlist.toml`); the npm tree with
  `npm audit --omit=dev` and its registry signatures;
- secrets in the tree (gitleaks, `.gitleaks.toml`);
- the workflows themselves (zizmor), and ruff's security rules (`S`) over the code.

Every release carries CycloneDX bills of materials for what it installs and bundles, in
`sbom/` beside its manifest (`deploy/sbom.sh`). What the repository's GitHub plan does
not offer yet, and what to switch on when it does, is in `docs/DEPLOY.md` ("What the
GitHub plan still leaves open").
