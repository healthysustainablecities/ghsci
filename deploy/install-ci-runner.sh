#!/usr/bin/env bash
# Register the CI runner: a SECOND, unprivileged Actions runner beside the
# deploy one. See docs/adr/0010-self-hosted-ci-compute.md.
#
#     sudo deploy/install-ci-runner.sh <registration-token>
#
# Mint the token (expires in an hour) with:
#     gh api -X POST repos/healthysustainablecities/ghsci/actions/runners/registration-token --jq .token
#
# Idempotent: safe to re-run. It re-registers with --replace rather than
# stacking duplicate runners, and skips the download when the tarball is
# already present and verified.
#
# What it deliberately does NOT do: install a sudoers entry. The deploy runner
# has one (deploy/sudoers/ghsci-deploy) because switch.sh must stop services
# and install units. CI runs whatever is on the branch, so the two must not be
# the same identity — that is the one property of ADR 0010 that cannot be
# traded for convenience. If you find yourself wanting to give this user sudo,
# the job you are trying to run belongs on the deploy runner instead.
set -euo pipefail

RUNNER_VERSION="${GHSCI_RUNNER_VERSION:-2.337.0}"
RUNNER_SHA256="70920811a4f8ad4328818682bca5c6469c1c942fab52448868071d0063816613"
RUNNER_USER="${GHSCI_CI_RUNNER_USER:-ghsci-ci}"
RUNNER_DIR="${GHSCI_CI_RUNNER_DIR:-/opt/actions-runner-ci}"
REPO_URL="https://github.com/healthysustainablecities/ghsci"
LABELS="self-hosted,ghsci-ci"
DEPLOY_USER="ghsci"

die() { echo "FAIL: $*" >&2; exit 1; }
say() { echo "==> $*"; }

TOKEN="${1:-${GHSCI_RUNNER_TOKEN:-}}"
[ "$(id -u)" -eq 0 ] || die "run as root: useradd and svc.sh install both need it"
[ -n "$TOKEN" ] || die "usage: $0 <registration-token>  (see the header for how to mint one)"

# The whole point of this script is that CI is not the deploy identity. If the
# two ever collapse onto one account, every pull request can run code as the
# user that switches releases — so this is a refusal, not a warning.
[ "$RUNNER_USER" != "$DEPLOY_USER" ] || die \
  "refusing to install the CI runner as '$DEPLOY_USER': that user holds the
   systemctl sudoers entry and can switch a release (ADR 0010)"

say "1/5 creating the unprivileged $RUNNER_USER user"
if id "$RUNNER_USER" >/dev/null 2>&1; then
  echo "    exists already"
else
  useradd -r -m -d "$RUNNER_DIR" -s /bin/bash "$RUNNER_USER"
fi
# Membership in the deploy group would hand CI read access to /opt/ghsci —
# databases, uploads, the host .env and its secrets — which is most of what the
# separation is protecting.
if id -nG "$RUNNER_USER" | tr ' ' '\n' | grep -qx "$DEPLOY_USER"; then
  die "$RUNNER_USER is in the '$DEPLOY_USER' group; remove it (gpasswd -d $RUNNER_USER $DEPLOY_USER)"
fi
[ -f "/etc/sudoers.d/$RUNNER_USER" ] && die "/etc/sudoers.d/$RUNNER_USER exists — CI must not have sudo"

say "2/5 fetching the runner $RUNNER_VERSION"
mkdir -p "$RUNNER_DIR"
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
[ -x "$RUNNER_DIR/bin/installdependencies.sh" ] && "$RUNNER_DIR/bin/installdependencies.sh" >/dev/null

say "4/5 registering as '$RUNNER_USER' with labels $LABELS"
# config.sh refuses to run as root, and must not: the runner executes jobs as
# whoever configured it.
sudo -u "$RUNNER_USER" -H bash -c "cd '$RUNNER_DIR' && ./config.sh \
  --url '$REPO_URL' --token '$TOKEN' --labels '$LABELS' \
  --name ghsci-ci --work _work --unattended --replace"

say "5/5 installing and starting the service"
( cd "$RUNNER_DIR" && ./svc.sh install "$RUNNER_USER" && ./svc.sh start )

cat <<DONE

==> Registered. Confirm it is online and correctly labelled:

      gh api repos/healthysustainablecities/ghsci/actions/runners \\
        --jq '.runners[]|{name,status,busy,labels:[.labels[].name]}'

    Then point CI at it — this is the switch, and it is the ONLY step that
    changes what runs where:

      gh variable set CI_RUNNER_LABELS \\
        --repo healthysustainablecities/ghsci --body '["self-hosted","ghsci-ci"]'

    To roll back, delete the variable; all 14 jobs return to ubuntu-latest with
    no revert commit.
DONE
