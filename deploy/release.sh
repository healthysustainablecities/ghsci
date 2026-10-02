#!/usr/bin/env bash
# Build an immutable GHSCI release candidate under /opt/ghsci/releases/<id>.
#
# Builds only. It never touches `current`, never restarts a service and never
# writes to `data/` — so a failed candidate leaves production exactly as it was,
# and `switch.sh` is the only script that can change what is serving.
#
#     deploy/release.sh <git-ref> [release-id]
#
# Layout produced:
#     releases/<id>/source/            checkout of <git-ref>
#     releases/<id>/venv/              runtime venv, hash-installed
#     releases/<id>/duckdb-extensions/ release-local spatial
#     releases/<id>/web/build/         built frontend (static; NO node_modules)
#     releases/<id>/ghsci-*.whl        the artifact that actually gets installed
#     releases/<id>/release-manifest.json  written whole, validated, atomically
#     releases/<id>/release.env        GHSCI_CODE_VERSION for both units
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
REF="${1:?usage: release.sh <git-ref> [release-id]}"
LOCK="$APP_DIR/.deploy.lock"

# flock around the WHOLE script. Two concurrent builds would race on the shared
# pip/npm caches and on the releases directory; the runner serializes its own
# jobs, but an operator running this by hand does not know that.
#
# INHERITED when deploy.sh already holds it. One lock must span
# build -> switch -> prune -> asset GC, because those phases share a
# retained-release snapshot: a second deploy slipping in between them could
# collect an asset the first is about to publish against. Re-acquiring here
# would deadlock against our own parent, so the parent exports this instead.
if [ "${GHSCI_DEPLOY_LOCK_HELD:-}" != "1" ]; then
  exec 9>"$LOCK"
  flock -n 9 || { echo "another deploy holds $LOCK" >&2; exit 1; }
fi

SRC_REPO="${GHSCI_SOURCE_REPO:-$APP_DIR/source.git}"
COMMIT="$(git -C "$SRC_REPO" rev-parse "$REF")"
ID="${2:-$(date -u +%Y%m%dT%H%M%SZ)-${COMMIT:0:8}}"
R="$APP_DIR/releases/$ID"

[ -e "$R" ] && { echo "release $ID already exists" >&2; exit 1; }
mkdir -p "$R"

# One cleanup path for everything the build can leave behind. The smoke test
# (step 11) starts a server and renames the source tree away, so a bare
# `rm -rf "$R"` trap would strand a uvicorn process and a hidden source/ on any
# failure between those points.
GATE_DIR=""
SMOKE_DIR=""
SMOKE_PID=""
cleanup() {
  rc=$?
  # `if`, not `&&` chains: under `set -e` a chain whose test is false aborts the
  # trap, so the FIRST inapplicable step silently skipped every step after it —
  # which is how a failed build kept its release directory.
  if [ -n "$SMOKE_PID" ]; then
    kill "$SMOKE_PID" 2>/dev/null || true
    wait "$SMOKE_PID" 2>/dev/null || true
  fi
  if [ -n "$GATE_DIR" ]; then rm -rf "$GATE_DIR"; fi
  if [ -n "$SMOKE_DIR" ]; then rm -rf "$SMOKE_DIR"; fi
  if [ -d "$R/.source-hidden" ]; then mv "$R/.source-hidden" "$R/source"; fi
  # A half-built candidate must not be mistaken for a usable one. `switch.sh`
  # refuses anything without a manifest anyway, but do not let releases/ fill
  # with rubble.
  if [ "$rc" -ne 0 ]; then rm -rf "$R"; fi
  exit "$rc"
}
# INT/TERM as well as EXIT. A bare EXIT trap does not fire when the shell is
# signalled, which on a killed run left the smoke uvicorn alive and a half-built
# release on disk.
trap cleanup EXIT INT TERM

say() { echo "==> $*"; }
die() { echo "FAIL: $*" >&2; exit 1; }

say "1/12 materialising source at $COMMIT"
git -C "$SRC_REPO" worktree add --detach "$R/source" "$COMMIT" >/dev/null
git -C "$SRC_REPO" worktree prune >/dev/null 2>&1 || true
# The worktree leaves a .git FILE pointing back into the shared repo. Remove it:
# a release must not be able to resolve its version from a mutable repo that has
# moved on — release.env is the single authority (step 6).
rm -rf "$R/source/.git"

say "2/12 creating venv and installing hash-locked dependencies"
# NOT bare `python3`: on Ubuntu that is whatever the distro ships (3.10 on the
# hpc4ai box) while pyproject requires >=3.12. pip's failure mode for that is a
# resolution error naming some transitive dependency — "no matching distribution
# found for contourpy==1.3.3" — which reads as a broken lockfile rather than a
# wrong interpreter. Assert it here, where the message can say what is actually
# wrong.
PYTHON="${GHSCI_PYTHON:-python3.12}"
command -v "$PYTHON" >/dev/null 2>&1 || die \
  "interpreter '$PYTHON' not found. pyproject requires >=3.12; set GHSCI_PYTHON to
   the right one (try: ls /usr/bin/python3.*)"
[ "$("$PYTHON" -c 'import sys; print(sys.version_info >= (3, 12))')" = "True" ] \
  || die "$PYTHON is $("$PYTHON" -V 2>&1) but pyproject requires >=3.12"
"$PYTHON" -m venv "$R/venv"
V="$R/venv/bin"
"$V/python" -m pip install --quiet --upgrade pip
"$V/pip" install --quiet --require-hashes -r "$R/source/build-requirements.lock.txt"
"$V/pip" install --quiet --require-hashes -r "$R/source/requirements.lock.txt"

say "3/12 gating the candidate on the project's own checks"
# The deploy's only code-correctness gate, and it lives HERE rather than in
# ci.yml on purpose. deploy.yml gates the automatic path on `workflow_run: CI
# success`, which is unreachable whenever GitHub-hosted runners are not running
# our jobs (billing, an outage, a quota) — and `workflow_dispatch`, the path an
# operator actually reaches for when that happens, bypasses that gate by
# construction. So a gate that exists only in CI is off in precisely the
# situation it exists for. On the runner it costs nothing and neither path can
# skip it.
#
# Built and run OUTSIDE $R, against a COPY of the tree: the shipped release must
# stay the hash-locked runtime install of step 2, so no test dependency, egg-info
# or cache from this step can reach the artifact.
command -v make >/dev/null 2>&1 || die "make is not installed on the build host"
GATE_DIR="$(mktemp -d)"
cp -a "$R/source" "$GATE_DIR/source"
"$PYTHON" -m venv "$GATE_DIR/venv"
G="$GATE_DIR/venv/bin"
"$G/python" -m pip install --quiet --upgrade pip
# The LOCKED versions, the ones step 2 ships. This used to be
# `pip install .[test,server]`, which resolves pyproject's ranges fresh from
# PyPI, so the gate tested whatever was newest that day, not what the release
# runs. On 2026-10-01 a quackosm release that removed a module the OSM loader
# imports blocked the deploy of code that had not changed. Production was never
# at risk, since it runs the lock.
#
# requirements-test.lock.txt is uv.lock's export with `--extra server --extra
# test`: every runtime pin of requirements.lock.txt at the same version, plus
# the test tools. `make lint` ends in lock-check, which keeps it in step with
# uv.lock and checks it with the lock's own `uv`, not the host's. `server` is
# needed because the type gate covers src/ghsci_server, whose imports do not
# resolve without psycopg. The project itself goes in with no dependencies of its
# own, built against the build lock, like the wheel in steps 4-5.
"$G/pip" install --quiet --require-hashes -r "$GATE_DIR/source/build-requirements.lock.txt"
"$G/pip" install --quiet --require-hashes -r "$GATE_DIR/source/requirements-test.lock.txt"
"$G/pip" install --quiet --no-deps --no-build-isolation "$GATE_DIR/source"
"$G/pip" check || die "the gate's locked install is inconsistent (pip check)"
# Tiers 1-3 (decorator + unit + contract), not test-pre-merge: tier 4 also
# reaches the network for loader fixtures, which a deploy must not depend on.
#
# Tier 3 carries a Postgres leg — the adapter the server edition actually runs
# — and tests/conftest.py SKIPS it rather than failing when
# GHSCI_TEST_POSTGRES_DSN is unset. That is the honest default for a box with
# no cluster, and it was silently the case on THIS box, which has one: every
# Postgres contract test skipped, so a Postgres-only change shipped with the
# gate verifying nothing about it. deploy.yml now passes the runner's own
# cluster through (the same GHSCI_CI_POSTGRES_DSN repository variable ci.yml
# uses), and the probe below makes an unreachable one an explicit failure
# rather than a suite that skips its way to green.
# The gate must not read the LIVE deployment's state, and on this box it did:
# `default_env_paths()` is [GHSCI_APP_DIR/.env, ./.env] with GHSCI_APP_DIR
# defaulting to /opt/ghsci, and the FIRST existing file wins — so production's
# own .env shadowed the fixture .env a test had just written, and
# `auth.sentinel_path` (absolute, /opt/ghsci/.auth-enforced) made every test
# that builds an app see a deployment that had completed the multi-user
# cutover. Three tests failed for reasons that were true of the HOST, not of
# the candidate. Same trap the smoke test in step 11 documents; same fix.
# Probed HERE rather than inside the gate subshell below: a `die` in a subshell
# exits only the subshell, so the failure would surface as the generic "the
# candidate fails the project's own gate" and blame the code for a credential.
# The DSN itself is never echoed — it may carry a password.
GATE_DSN="${GHSCI_TEST_POSTGRES_DSN:-}"
if [ -n "$GATE_DSN" ]; then
  say "    probing the Postgres named by GHSCI_TEST_POSTGRES_DSN"
  GHSCI_TEST_POSTGRES_DSN="$GATE_DSN" "$G/python" -c 'import os, psycopg
psycopg.connect(os.environ["GHSCI_TEST_POSTGRES_DSN"], connect_timeout=5).close()' \
    || die "GHSCI_TEST_POSTGRES_DSN is set but the gate cannot connect. The
   deploy runner runs as its OWN user, so the CI runner's ~/.pgpass does not
   apply to it — see docs/DEPLOY.md, 'the release gate needs its own
   credential'. Unset the variable to gate without the Postgres leg; leaving it
   set and broken would let the whole leg skip its way to green."
fi

( cd "$GATE_DIR/source"
  for var in $(env | sed -n 's/^\(GHSCI_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$var"; done
  mkdir -p "$GATE_DIR/app"
  export GHSCI_APP_DIR="$GATE_DIR/app"
  export GHSCI_AUTH__SENTINEL_PATH="$GATE_DIR/app/.auth-enforced"
  # Re-exported after the sweep above, which unsets every GHSCI_* variable this
  # one included. `GATE_DSN` is a plain shell variable, so `env` never lists it
  # and the sweep cannot reach it.
  if [ -n "$GATE_DSN" ]; then
    export GHSCI_TEST_POSTGRES_DSN="$GATE_DSN"
  fi
  make lint type-check test-fast \
    PY="$G/python" LINT_IMPORTS="$G/lint-imports" UV="$G/uv" ) \
  || die "the candidate fails the project's own gate (make lint / type-check /
   test-fast). Nothing was built past this point and nothing was switched —
   production is serving exactly what it was serving before."
rm -rf "$GATE_DIR"
GATE_DIR=""

say "4/12 building the wheel (isolation OFF, so nothing resolves at build time)"
# --no-build-isolation is the point: with isolation on, pip fetches the build
# backend itself from the network, outside every hash installed above.
"$V/pip" wheel --quiet --no-deps --no-build-isolation -w "$R" "$R/source"
WHEEL="$(ls "$R"/ghsci-*.whl)"
[ -f "$WHEEL" ] || die "no wheel produced"

say "5/12 installing the wheel with no index"
# --no-index guarantees install-time fetches nothing; --no-deps because the
# dependency set was already installed under --require-hashes.
"$V/pip" install --quiet --no-deps --no-index "$WHEEL"
"$V/pip" check || die "pip check failed"

DUCKDB_VERSION="$("$V/python" -c 'import duckdb; print(duckdb.__version__)')"
PINNED="$(grep -oE 'duckdb==[0-9.]+' "$R/source/pyproject.toml" | head -1 | cut -d= -f3)"
[ "$DUCKDB_VERSION" = "$PINNED" ] || die "duckdb $DUCKDB_VERSION != pin $PINNED"

say "6/12 installing release-local DuckDB spatial"
mkdir -p "$R/duckdb-extensions"
"$V/python" - "$R/duckdb-extensions" <<'PY'
import sys, duckdb
duckdb.connect(":memory:", config={"extension_directory": sys.argv[1]}).execute("INSTALL spatial")
PY
SPATIAL="$(find "$R/duckdb-extensions" -name 'spatial.duckdb_extension' | head -1)"
[ -f "$SPATIAL" ] || die "spatial extension not installed"

say "7/12 resolving the authoritative code version"
PKG_VERSION="$("$V/python" -c 'from importlib import metadata; print(metadata.version("ghsci"))')"
CODE_VERSION="${COMMIT:0:7}/$PKG_VERSION"
printf 'GHSCI_CODE_VERSION=%s\n' "$CODE_VERSION" > "$R/release.env"
# The candidate must be able to name itself. An immutable release has no .git,
# so without release.env every run and incident row records "unknown" — losing
# exactly the revision an incident exists to identify. Assert through the real
# code path, with the env applied the way systemd will apply it.
RESOLVED="$(GHSCI_CODE_VERSION="$CODE_VERSION" "$V/python" -c \
  'from ghsci.code_version import code_version; print(code_version())')"
[ "$RESOLVED" = "$CODE_VERSION" ] || die "code_version resolved to '$RESOLVED'"
case "$RESOLVED" in unknown*|*/unknown) die "code_version is unknown" ;; esac

say "8/12 probing DuckDB geometry storage from the INSTALLED wheel"
# From the wheel, not the source tree: the gate must test the artifact that
# ships. A probe run from `source/` would pass even if packaging dropped it.
( cd "$R" && "$V/python" -m ghsci.tools.duckdb_geometry_probe --in-process \
    --extension-dir "$R/duckdb-extensions" ) || die "geometry probe failed"

say "9/12 building the frontend"
# Built with the host's Node; no version is pinned. The versions go into the
# manifest, so a byte difference between two releases can be traced to them.
NODE_VERSION="$(node --version)"
NPM_VERSION="$(npm --version)"
cp -a "$R/source/svelte" "$R/web"
# npm ci needs package.json AND package-lock.json in its working directory.
#
# NOT --silent on `npm ci`. It suppresses the EUSAGE body, so a lockfile that is
# out of sync with package.json fails the release with no reason attached — the
# actual message ("Missing: @emnapi/core from lock file") is the whole diagnosis,
# and losing it cost a build cycle. That desync happens whenever the lock is
# regenerated on a different platform than it is installed on: npm prunes
# optional dependencies that do not apply to the generating host, and Linux-only
# entries vanish when `npm install` runs on macOS. Regenerate the lock on Linux.
( cd "$R/web" && npm ci --no-audit --no-fund )
# The frontend's own gate, before a byte of it is built. deploy.yml waits on the
# Python CI only, so a frontend that failed frontend.yml (or never ran it) would
# otherwise build and switch in. Same isolation as step 3: no GHSCI_* from the
# host reaches the candidate's tests, and it runs in a copy of the WHOLE tree,
# not in $R/web. $R/web is svelte/ on its own, and a frontend test may read
# outside it: the defaults contract test checks the backend's schema fixture in
# tests/fixtures/. Every gate is chained with && because `set -e` does not apply
# inside a subshell whose status `||` tests: a failing check would run on into
# the next. vitest drives a real Chromium (browser mode) and CI shares this box,
# so browser suites take one host-wide lock. It is a DIRECTORY: CI's user and
# this one both open it, and Linux (fs.protected_regular) refuses the O_CREAT
# open flock makes on another user's regular file in /tmp. On a directory that
# open fails with EISDIR and flock retries it read-only, which works for anyone.
GATE_DIR="$(mktemp -d)"
cp -a "$R/source" "$GATE_DIR/source"
( cd "$GATE_DIR/source/svelte" \
  && npm ci --no-audit --no-fund \
  && for var in $(env | sed -n 's/^\(GHSCI_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$var"; done \
  && npx playwright install --only-shell chromium \
  && npm run check \
  && npm run lint \
  && mkdir -p /tmp/ghsci-browser-suites.lockdir \
  && flock /tmp/ghsci-browser-suites.lockdir npx vitest run ) \
  || die "the frontend fails its own gate (check / lint / vitest). Nothing was
   built past this point and nothing was switched — production is serving
   exactly what it was serving before."
rm -rf "$GATE_DIR"
GATE_DIR=""
# The build that ships, held to the enforced absolute bundle budgets
# (svelte/scripts/bundle-budgets.json). CI also compares against the merge base;
# there is no base build here, so only the absolute budgets are judged.
( cd "$R/web" \
  && npm run build --silent \
  && node scripts/profile-bundle.mjs --output "$R/.bundle-profile.json" \
  && node scripts/bundle-budget.mjs --head "$R/.bundle-profile.json" ) \
  || die "the frontend failed to build, or its build is over an enforced bundle
   budget (svelte/scripts/bundle-budgets.json; the table above says which).
   Nothing was switched — production is serving exactly what it was serving
   before."
# NOTE: no prod-only `npm ci --omit=dev` reinstall. adapter-static output is a
# directory of files with no runtime dependencies — nothing in the release
# executes JavaScript, so the release carries no node_modules at all.
rm -rf "$R/web/node_modules"
[ -f "$R/web/build/index.html" ] || die \
  "no index.html in the build — adapter-static needs fallback:'index.html'"

say "10/12 digesting the frontend"
# Written before the smoke test because the smoke test checks the served shell
# against it, and before the manifest because the manifest embeds it. One
# implementation, shared with switch.sh, so build and verify cannot drift.
"$V/python" -m ghsci.tools.frontend_assets digest "$R/web/build" \
  > "$R/.frontend-manifest.json" || die "frontend digest failed"
FRONTEND_FILES="$("$V/python" -c \
  "import json;print(json.load(open('$R/.frontend-manifest.json'))['file_count'])")"
INDEX_SHA="$("$V/python" -c \
  "import json;print(json.load(open('$R/.frontend-manifest.json'))['index_html'])")"

say "11/12 smoke-testing the candidate with the source tree renamed away"
# The ONLY proof the wheel and the built frontend are self-sufficient. If either
# still reaches into source/, this is where it shows — not in production.
mv "$R/source" "$R/.source-hidden"
"$V/python" -c 'import ghsci.api.app, ghsci.orchestration.worker' \
  || die "wheel is not self-sufficient"
# The server edition's driver, asserted at BUILD time. release.sh installs
# requirements.lock.txt with --require-hashes and then the wheel with
# --no-deps --no-index, so anything missing from that lock is missing from the
# release — and a GHSCI_EDITION=server deployment would discover it at startup,
# after the cutover, with the DuckDB data already left behind. Cheap here,
# expensive there.
"$V/python" - <<'PY' || die "the release cannot bring up the Postgres edition.
   Either psycopg is missing from requirements.lock.txt (export with
   --extra server) or the adapter's migrations were not packaged (see
   [tool.setuptools.package-data] in pyproject.toml)."
from importlib import resources

import ghsci_server.storage_postgres  # the overlay, and psycopg under it

# NOT just the import: the adapter bootstraps its schema through
# resources.files() on this directory, which from a source checkout is an
# implicit namespace package and always resolves — and from a wheel resolved
# to nothing at all, because package-data never listed the .sql files. A
# cutover discovered that at the first connection, mid-window.
directory = resources.files("ghsci_server.storage_postgres.migrations")
sql = [entry.name for entry in directory.iterdir() if entry.name.endswith(".sql")]
assert sql, "no Postgres migrations in the release"
assert (directory / "CHECKSUMS.txt").is_file(), "no Postgres migration checksums"
PY

# A real server, not a TestClient: create_app_from_deployment has production
# requirements (uploads_dir and friends) and TestClient would let whatever .env
# happens to be on the build box leak in. `env -i` clears every inherited
# GHSCI_* so the candidate is exercised under exactly the config named here.
SMOKE_DIR="$(mktemp -d)"
SMOKE_PORT="$("$V/python" -c \
  'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')"
# `9>&-` closes the flock descriptor for the smoke server. Without it the child
# INHERITS the deployment lock, so an orphaned uvicorn — one that outlives a
# killed release — holds `.deploy.lock` indefinitely and every later deploy fails
# with "another deploy holds the lock" while nothing that looks like a deploy is
# running. Observed exactly once, which was enough.
#
# Run from / so nothing can resolve out of the (hidden) source tree by cwd.
# That makes every RELATIVE default in DeploymentConfig resolve against /, which
# is not writable — so each one has to be pinned into $SMOKE_DIR above, not just
# the obviously stateful ones. `lineage.file_path` defaults to `logs/openlineage`
# and is how this was discovered.
#
# `auth.sentinel_path` is the one default that is ABSOLUTE (/opt/ghsci/.auth-enforced),
# so `cd /` does not neutralise it: the candidate would read the LIVE host's
# activation sentinel. With `env -i` clearing GHSCI_AUTH__MODE the candidate runs
# as `disabled`, and mode=disabled + sentinel present is exactly the combination
# check_startup_invariants refuses — so on any host that has completed the
# multi-user cutover, every release build died here with "candidate died on
# startup". It is a latent trap: the build passes until the day the box
# activates enforcement, then blocks every deploy. Point it at $SMOKE_DIR like
# every other host path, so the candidate smoke-tests as the non-activated
# deployment its other settings already describe.
#
# `exec` is load-bearing. Without it `$!` is the PID of this SUBSHELL, and uvicorn
# is the subshell's child — so `kill "$SMOKE_PID"` reaps the wrapper and leaves the
# server orphaned to init, holding its (already unlinked) release tree open. That
# leaked one idle uvicorn per deploy, invisibly: cleanup removed $SMOKE_DIR and
# reported success every time. Found at 23 strays, ~6 GiB RSS, the oldest 7 days
# up, pinning deleted releases so their disk was never reclaimed. `exec` replaces
# the subshell with `env`, which execs uvicorn in turn, so `$!` is the server.
( cd / && exec env -i PATH="/usr/bin:/bin" HOME="$SMOKE_DIR" \
    GHSCI_CODE_VERSION="$CODE_VERSION" \
    GHSCI_STORAGE__DATA_DIR="$SMOKE_DIR/data" \
    GHSCI_STORAGE__UPLOADS_DIR="$SMOKE_DIR/uploads" \
    GHSCI_CACHE__DIR="$SMOKE_DIR/cache" \
    GHSCI_LINEAGE__FILE_PATH="$SMOKE_DIR/lineage" \
    GHSCI_AUTH__SENTINEL_PATH="$SMOKE_DIR/.auth-enforced" \
    GHSCI_SERVER__FRONTEND_DIR="$R/web/build" \
    GHSCI_SERVER__SERVE_FRONTEND=true \
    GHSCI_SERVER__ENABLE_DOCS=false \
    "$V/uvicorn" ghsci.api:create_app_from_deployment --factory \
      --host 127.0.0.1 --port "$SMOKE_PORT" > "$SMOKE_DIR/uvicorn.log" 2>&1 ) 9>&- &
SMOKE_PID=$!
B="http://127.0.0.1:$SMOKE_PORT"
for _ in $(seq 1 60); do
  curl -fsS "$B/api/v1/health" >/dev/null 2>&1 && break
  kill -0 "$SMOKE_PID" 2>/dev/null || { cat "$SMOKE_DIR/uvicorn.log"; die "candidate died on startup"; }
  sleep 1
done
NAV_ACCEPT='Accept: text/html,*/*;q=0.8'
smoke() {  # smoke <label> <expected-status> <path> [curl args...]
  local label=$1 want=$2 path=$3; shift 3
  local got; got="$(curl -s -o "$SMOKE_DIR/body" -w '%{http_code}' "$@" "$B$path")"
  [ "$got" = "$want" ] || die "smoke: $label — $path returned $got, wanted $want"
}
smoke "shell"        200 /
[ "$(shasum -a 256 < "$SMOKE_DIR/body" | cut -d' ' -f1)" = "$INDEX_SHA" ] \
  || die "smoke: / did not serve the index.html this release built"
# A NAVIGATION — curl's default `*/*` 404s here by design (tests/_support/spa.py).
smoke "deep link"    200 /settings/population -H "$NAV_ACCEPT"
smoke "health"       200 /api/v1/health
"$V/python" -c "
import json,sys; d=json.load(open('$SMOKE_DIR/body'))
sys.exit(0 if d.get('code_version')=='$CODE_VERSION' else 1)" \
  || die "smoke: /api/v1/health does not report code_version $CODE_VERSION"
# */* is what curl and requests send. FastAPI 0.141+ no longer treats it as a
# navigation, so the frontend fallback declines it — and the /api guard still
# owes the RFC 9457 body rather than a bare 404.
smoke "unknown api"  404 /api/v1/nonexistent -H 'Accept: */*'
grep -q 'application/problem+json' "$SMOKE_DIR/body" 2>/dev/null \
  || "$V/python" -c "
import json,sys; d=json.load(open('$SMOKE_DIR/body'))
sys.exit(0 if d.get('code')=='not_found' else 1)" \
  || die "smoke: unknown /api path did not return an RFC 9457 problem"
# NOT a 404: the SPA is mounted at "/", so a disabled /docs falls through to the
# shell and correctly answers 200 (tests/e2e/test_docs_gate.py pins this). What
# must be true is that Swagger itself is not served.
smoke "docs gated"   200 /docs -H "$NAV_ACCEPT"
grep -qi 'swagger\|redoc' "$SMOKE_DIR/body" \
  && die "smoke: /docs served Swagger UI despite enable_docs=false"
# An asset the shell actually names, not one we hope exists.
ASSET="$(grep -oE '/_app/immutable/[A-Za-z0-9./_-]+\.js' "$R/web/build/index.html" | head -1)"
[ -n "$ASSET" ] || die "smoke: the shell references no immutable asset"
smoke "entry asset"  200 "$ASSET"

kill "$SMOKE_PID" 2>/dev/null; wait "$SMOKE_PID" 2>/dev/null || true
SMOKE_PID=""
rm -rf "$SMOKE_DIR"; SMOKE_DIR=""
mv "$R/.source-hidden" "$R/source"

say "12/12 writing the manifest"
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
WHEEL_SHA="$(sha "$WHEEL")"
SPATIAL_SHA="$(sha "$SPATIAL")"

# Built whole in memory and os.replace'd. Appending `sha256sum >> manifest.json`
# would produce a file that is no longer valid JSON, which nothing downstream
# could read — including the switch script's hash re-comparison.
"$V/python" - "$R" <<PY
import json, os, pathlib
r = pathlib.Path("$R")
frontend = json.loads((r / ".frontend-manifest.json").read_text())
frontend["node_version"] = "$NODE_VERSION"
frontend["npm_version"] = "$NPM_VERSION"
frontend["package_lock_sha256"] = "$(sha "$R/web/package-lock.json")"
doc = {
    "release_id": "$ID",
    "commit": "$COMMIT",
    "code_version": "$CODE_VERSION",
    "package_version": "$PKG_VERSION",
    "duckdb_version": "$DUCKDB_VERSION",
    # Which web runtime this release expects. Rollback reads it to choose the
    # nginx topology. ABSENT MEANS "node": every release built before the static
    # migration predates this field, and defaulting the other way would point
    # nginx at a uvicorn that cannot serve the SPA.
    "frontend_runtime": "static",
    # Whether this build understands multi-user enforcement (21_MULTI_USER.md
    # §4.0). Once the activation sentinel exists, switch.sh REFUSES any release
    # without it — rolling back to a pre-auth build would serve every project
    # unauthenticated to anyone who can reach the host, and nothing in the
    # older code would notice or complain.
    "supports_auth_enforcement": True,
    "wheel": {"path": os.path.relpath("$WHEEL", r), "sha256": "$WHEEL_SHA"},
    "spatial": {"path": os.path.relpath("$SPATIAL", r), "sha256": "$SPATIAL_SHA"},
    "frontend": frontend,
    "locks": {
        "requirements": "$(sha "$R/source/requirements.lock.txt")",
        "build_requirements": "$(sha "$R/source/build-requirements.lock.txt")",
    },
}
tmp = r / "release-manifest.json.tmp"
tmp.write_text(json.dumps(doc, indent=2) + "\n")
json.loads(tmp.read_text())          # validate before it becomes the manifest
os.replace(tmp, r / "release-manifest.json")
PY
rm -f "$R/.frontend-manifest.json"
"$V/pip" freeze > "$R/pip-freeze.txt"

say "applying permissions PER FILE TYPE"
# A recursive 0640 would strip +x from venv/bin/python and venv/bin/uvicorn and
# the release would not start. Directories and executables keep their bit.
find "$R" -type d -exec chmod 0750 {} +
find "$R" -type f -perm -u+x -exec chmod 0750 {} +
find "$R" -type f ! -perm -u+x -exec chmod 0640 {} +
if [ -n "${GHSCI_DEPLOY_OWNER:-}" ]; then
  chown -R "$GHSCI_DEPLOY_OWNER" "$R"   # deploy owns; the service reads via group
fi
chmod -R a-w "$R"                       # strip write AFTER modes are set
[ -x "$R/venv/bin/python" ]  || die "venv/bin/python lost its executable bit"
[ -x "$R/venv/bin/uvicorn" ] || die "venv/bin/uvicorn lost its executable bit"

trap - EXIT
echo
echo "release $ID built and verified"
echo "  commit        $COMMIT"
echo "  code_version  $CODE_VERSION"
echo "  duckdb        $DUCKDB_VERSION"
echo "  wheel sha256  $WHEEL_SHA"
echo "  frontend      $FRONTEND_FILES files, node $NODE_VERSION / npm $NPM_VERSION"
echo
echo "switch with: deploy/switch.sh $ID"
