#!/usr/bin/env bash
# Register a CI runner: an unprivileged Actions runner beside the deploy one.
# See docs/adr/0010-self-hosted-ci-compute.md. CI's jobs run in parallel, so
# register several — each with its own name and directory, all as the same user:
#
#     sudo GHSCI_CI_RUNNER_NAME=ghsci-ci-2 GHSCI_CI_RUNNER_DIR=/mnt/work/ghsci-ci/runner-2 \
#       GHSCI_CI_HOME=/mnt/work/ghsci-ci/home deploy/install-ci-runner.sh <registration-token>
#
# GHSCI_CI_HOME is the HOME the runner's jobs see: npm's, pip's and Playwright's
# caches live under it, so it belongs on the big volume with the runners, not in
# the user's passwd home on the root disk. Unset, jobs keep the passwd home.
# GHSCI_CI_TEST_WORKERS (default 8) caps pytest-xdist's `-n auto` per job, so
# several runners share the cores instead of each starting one worker per core.
# GHSCI_CI_RUNNER_LABEL (default ghsci-ci) is the pool it joins. One runner
# labelled ghsci-ci-light takes ci.yml's two seconds-long jobs (changes, promote)
# so they never queue behind the test jobs; it takes nothing else.
#
# Mint the token (expires in an hour) with:
#     gh api -X POST repos/healthysustainablecities/ghsci/actions/runners/registration-token --jq .token
#
# One directory per runner, and a FRESH one: config.sh refuses a directory that
# is already configured (`./svc.sh uninstall && ./config.sh remove` it first).
# The name must be unique too — --replace hands an existing runner's name to the
# new one, silently deregistering the old.
#
# What it deliberately does NOT do: give this user sudo, or make it the service
# user `ghsci`, which owns /opt/ghsci — the data, uploads and the host .env. CI
# runs whatever is on the branch, so it must be neither: that is the one
# property of ADR 0010 that cannot be traded for convenience. Production has no
# runner at all; it pulls its deploys (ADR 0013).
set -euo pipefail

RUNNER_VERSION="${GHSCI_RUNNER_VERSION:-2.337.0}"
RUNNER_SHA256="70920811a4f8ad4328818682bca5c6469c1c942fab52448868071d0063816613"
RUNNER_USER="${GHSCI_CI_RUNNER_USER:-ghsci-ci}"
RUNNER_DIR="${GHSCI_CI_RUNNER_DIR:-/opt/actions-runner-ci}"
RUNNER_NAME="${GHSCI_CI_RUNNER_NAME:-ghsci-ci}"
CI_HOME="${GHSCI_CI_HOME:-}"
TEST_WORKERS="${GHSCI_CI_TEST_WORKERS:-8}"
REPO_URL="https://github.com/healthysustainablecities/ghsci"
LABELS="self-hosted,${GHSCI_CI_RUNNER_LABEL:-ghsci-ci}"
SERVICE_USER="ghsci"

die() { echo "FAIL: $*" >&2; exit 1; }
say() { echo "==> $*"; }

TOKEN="${1:-${GHSCI_RUNNER_TOKEN:-}}"
[ "$(id -u)" -eq 0 ] || die "run as root: useradd and svc.sh install both need it"
[ -n "$TOKEN" ] || die "usage: $0 <registration-token>  (see the header for how to mint one)"

# The whole point of this script is that CI is not the service identity. If the
# two ever collapse onto one account, every pull request can run code as the
# user that owns production's data — so this is a refusal, not a warning.
[ "$RUNNER_USER" != "$SERVICE_USER" ] || die \
  "refusing to install the CI runner as '$SERVICE_USER': that user owns /opt/ghsci,
   its data and the host .env (ADR 0010)"

say "1/5 creating the unprivileged $RUNNER_USER user"
if id "$RUNNER_USER" >/dev/null 2>&1; then
  echo "    exists already"
else
  useradd -r -m -d "$RUNNER_DIR" -s /bin/bash "$RUNNER_USER"
fi
# Membership in the service group would hand CI read access to /opt/ghsci —
# databases, uploads, the host .env and its secrets — which is most of what the
# separation is protecting.
if id -nG "$RUNNER_USER" | tr ' ' '\n' | grep -qx "$SERVICE_USER"; then
  die "$RUNNER_USER is in the '$SERVICE_USER' group; remove it (gpasswd -d $RUNNER_USER $SERVICE_USER)"
fi
[ -f "/etc/sudoers.d/$RUNNER_USER" ] && die "/etc/sudoers.d/$RUNNER_USER exists — CI must not have sudo"

say "2/5 fetching the runner $RUNNER_VERSION"
# Private: this directory will hold the runner's credentials and every checkout,
# and the big volume it belongs on is shared with other tenants.
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_USER" "$RUNNER_DIR"
TARBALL="$RUNNER_DIR/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz"
if [ ! -f "$TARBALL" ]; then
  curl -fsSL -o "$TARBALL" \
    "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz"
fi
# Verified before extraction, not after: an unverified tarball has already run
# nothing, but an extracted one is a tree of scripts this script then executes.
echo "${RUNNER_SHA256}  ${TARBALL}" | sha256sum -c - >/dev/null \
  || die "checksum mismatch on $TARBALL — delete it and re-run"

say "3/5 extracting to $RUNNER_DIR"
tar xzf "$TARBALL" -C "$RUNNER_DIR"
chown -R "$RUNNER_USER":"$RUNNER_USER" "$RUNNER_DIR"
chmod 0750 "$RUNNER_DIR"   # the tarball's ./ entry can widen it again
# The runner is .NET, so it needs ICU or it dies at startup. Its own
# installdependencies.sh probes a hardcoded list of package NAMES
# (libicu71..libicu80 plus the 24.04 `t64` spellings) and on Ubuntu 22.04, which
# ships libicu70, it matches none of them and prints a wall of
# "E: Unable to locate package" while the box is in fact fine. Trusting its exit
# status either way is wrong: it is noisy on a good host and its package probing
# is not what determines whether the runner can start.
#
# So: run it, keep the output for diagnosis, and assert the thing that actually
# matters afterwards.
if [ -x "$RUNNER_DIR/bin/installdependencies.sh" ]; then
  say "    installing runner dependencies (log: $RUNNER_DIR/installdeps.log)"
  "$RUNNER_DIR/bin/installdependencies.sh" > "$RUNNER_DIR/installdeps.log" 2>&1 || true
fi
# grep reads all of ldconfig's output (no -q): with pipefail, -q exiting at the
# first match makes ldconfig die of SIGPIPE, and the pipeline fails at random.
if ldconfig -p | grep 'libicuuc\.so' >/dev/null; then
  echo "    ICU present — any package errors above were version probing, not a problem"
else
  die "no ICU on this host (no libicuuc.so in the linker cache), so the runner
   will not start. Install your release's ICU package — on Ubuntu it is
   libicu<NN>, matching \`. /etc/os-release\` — or, if ICU genuinely cannot be
   installed, set DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 in the runner service
   environment. See $RUNNER_DIR/installdeps.log for what was attempted."
fi

say "4/5 registering '$RUNNER_NAME' as '$RUNNER_USER' with labels $LABELS"
# config.sh refuses to run as root, and must not: the runner executes jobs as
# whoever configured it.
sudo -u "$RUNNER_USER" -H bash -c "cd '$RUNNER_DIR' && ./config.sh \
  --url '$REPO_URL' --token '$TOKEN' --labels '$LABELS' \
  --name '$RUNNER_NAME' --work _work --unattended --replace"

say "5/5 installing the service in ci.slice, then starting it"
( cd "$RUNNER_DIR" && ./svc.sh install "$RUNNER_USER" )
# CI shares this box with production, so production must win every contest. A
# top-level slice weighted 20 against system.slice's default 100: Nice alone
# would not do it, because the CPU controller divides time between cgroups
# before any nice value is consulted. No dash in the name — systemd reads
# `ghsci-ci.slice` as a child of `ghsci.slice`. The OOM killer takes CI first,
# and CI's temp files (pytest, DuckDB spill) land on this runner's volume, not
# on the root disk production lives on.
#
# Memory is CAPPED for the whole slice, i.e. all runners together, not just
# deprioritised: OOMScoreAdjust picks the victim only once the box is already
# out of memory, and by then production has been starved too. Over MemoryHigh
# CI is throttled and reclaimed; at MemoryMax its own jobs are killed, inside the
# slice. TasksMax stops a runaway fork from exhausting the host's PIDs.
# Defaults sized for the 90 GB box (Postgres holds about 14 GB of it); override
# when the host or its load changes.
SVC="$(cat "$RUNNER_DIR/.service")"   # written by svc.sh install
printf '[Slice]\nCPUWeight=20\nMemoryHigh=%s\nMemoryMax=%s\nTasksMax=%s\n' \
  "${GHSCI_CI_MEMORY_HIGH:-32G}" "${GHSCI_CI_MEMORY_MAX:-40G}" "${GHSCI_CI_TASKS_MAX:-8192}" \
  > /etc/systemd/system/ci.slice
install -d -m 0700 -o "$RUNNER_USER" -g "$RUNNER_USER" "$RUNNER_DIR/_tmp"
if [ -n "$CI_HOME" ]; then
  install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_USER" "$CI_HOME"
  # CI's Postgres password lives in ~/.pgpass (DEPLOY.md), and the jobs read the
  # one under the HOME they run with: carry it over from the passwd home once.
  PASSWD_HOME="$(getent passwd "$RUNNER_USER" | cut -d: -f6)"
  if [ ! -f "$CI_HOME/.pgpass" ] && [ -f "$PASSWD_HOME/.pgpass" ]; then
    install -m 0600 -o "$RUNNER_USER" -g "$RUNNER_USER" "$PASSWD_HOME/.pgpass" "$CI_HOME/.pgpass"
  fi
fi
install -d "/etc/systemd/system/$SVC.d"
{
  printf '[Service]\nSlice=ci.slice\nOOMScoreAdjust=500\nEnvironment=TMPDIR=%s/_tmp\n' "$RUNNER_DIR"
  printf 'Environment=PYTEST_XDIST_AUTO_NUM_WORKERS=%s\n' "$TEST_WORKERS"
  if [ -n "$CI_HOME" ]; then printf 'Environment=HOME=%s\n' "$CI_HOME"; fi
} > "/etc/systemd/system/$SVC.d/ci.conf"
systemctl daemon-reload
( cd "$RUNNER_DIR" && ./svc.sh start )

cat <<DONE

==> Registered. Confirm it is online and correctly labelled:

      gh api repos/healthysustainablecities/ghsci/actions/runners \\
        --jq '.runners[]|{name,status,busy,labels:[.labels[].name]}'

    If this is the first CI runner, point CI at the label — the ONLY step that
    changes what runs where (every further runner just joins the pool):

      gh variable set CI_RUNNER_LABELS \\
        --repo healthysustainablecities/ghsci --body '["self-hosted","ghsci-ci"]'

    For the light runner (GHSCI_CI_RUNNER_LABEL=ghsci-ci-light), the same once:

      gh variable set CI_LIGHT_RUNNER_LABELS \\
        --repo healthysustainablecities/ghsci --body '["self-hosted","ghsci-ci-light"]'
DONE
