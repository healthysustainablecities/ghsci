#!/usr/bin/env bash
# Build an immutable GHSCI release candidate under /opt/ghsci/releases/<id>.
#
# Builds only. It never touches `current`, never restarts a service and never
# writes to `data/` — so a failed candidate leaves production exactly as it was,
# and `switch.sh` is the only script that can change what is serving.
#
# Runs no tests. CI is the only code gate (ADR 0010, amended 2026-10-05), and
# deploy.sh ships only the commit CI verified; what is checked here is the
# ARTIFACT — that it installs from the locks, imports without its source tree,
# and serves — which CI never sees.
#
#     deploy/release.sh <git-ref> [release-id]
#
# Layout produced:
#     releases/<id>/source/            checkout of <git-ref>
#     releases/<id>/venv/              runtime venv, hash-installed
#     releases/<id>/duckdb-extensions/ release-local spatial
#     releases/<id>/report-fonts/      the reports' CJK fonts (install-report-fonts.sh)
#     releases/<id>/web/build/         built frontend (static; NO node_modules)
#     releases/<id>/ghsci-*.whl        the artifact that actually gets installed
#     releases/<id>/release-manifest.json  written whole, validated, atomically
#     releases/<id>/release.env        GHSCI_CODE_VERSION for both units
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
REF="${1:?usage: release.sh <git-ref> [release-id]}"
LOCK="$APP_DIR/.deploy.lock"

# flock around the WHOLE script. Two concurrent builds would race on the shared
# pip/npm caches and on the releases directory.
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
# Pull deploys (deploy.sh as root) hand over the candidate as a `git archive`
# tarball and run this as the unprivileged service user, which has no access to
# root's git mirror. Then <git-ref> must already be the full commit id.
SOURCE_TARBALL="${GHSCI_SOURCE_TARBALL:-}"
if [ -n "$SOURCE_TARBALL" ]; then
  case "$REF" in
    *[!0-9a-f]* | "") echo "with GHSCI_SOURCE_TARBALL the ref must be a full commit id, got '$REF'" >&2; exit 1 ;;
  esac
  [ "${#REF}" -eq 40 ] || { echo "with GHSCI_SOURCE_TARBALL the ref must be a full commit id, got '$REF'" >&2; exit 1; }
  COMMIT="$REF"
else
  COMMIT="$(git -C "$SRC_REPO" rev-parse "$REF")"
fi
ID="${2:-$(date -u +%Y%m%dT%H%M%SZ)-${COMMIT:0:8}}"
R="$APP_DIR/releases/$ID"

[ -e "$R" ] && { echo "release $ID already exists" >&2; exit 1; }
mkdir -p "$R"

# One cleanup path for everything the build can leave behind. The smoke test
# (step 10) starts a server and renames the source tree away, so a bare
# `rm -rf "$R"` trap would strand a uvicorn process and a hidden source/ on any
# failure between those points.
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

say "1/11 materialising source at $COMMIT"
if [ -n "$SOURCE_TARBALL" ]; then
  mkdir -p "$R/source"
  tar -x -f "$SOURCE_TARBALL" -C "$R/source"
else
  git -C "$SRC_REPO" worktree add --detach "$R/source" "$COMMIT" >/dev/null
  git -C "$SRC_REPO" worktree prune >/dev/null 2>&1 || true
  # The worktree leaves a .git FILE pointing back into the shared repo. Remove
  # it: a release must not be able to resolve its version from a mutable repo
  # that has moved on — release.env is the single authority (step 6).
  rm -rf "$R/source/.git"
fi

say "2/11 creating venv and installing hash-locked dependencies"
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
# The build requirements first, hash-checked: they carry pip itself and uv, so
# nothing unverified is fetched and nothing is needed on the host. Then uv.lock,
# the one Python lock, rendered with its hashes — --frozen, so nothing
# re-resolves at deploy time (CI's lock-check proved it matches pyproject) — and
# with the server extra, so either edition can run.
"$V/pip" install --quiet --require-hashes -r "$R/source/build-requirements.lock.txt"
( cd "$R/source" && "$V/uv" export --frozen --quiet --format requirements.txt --no-emit-project \
    --no-dev --extra server -o "$R/requirements.lock.txt" ) || die "uv export failed"
"$V/pip" install --quiet --require-hashes -r "$R/requirements.lock.txt"

say "3/11 building the wheel (isolation OFF, so nothing resolves at build time)"
# --no-build-isolation is the point: with isolation on, pip fetches the build
# backend itself from the network, outside every hash installed above.
"$V/pip" wheel --quiet --no-deps --no-build-isolation -w "$R" "$R/source"
WHEEL="$(ls "$R"/ghsci-*.whl)"
[ -f "$WHEEL" ] || die "no wheel produced"

say "4/11 installing the wheel with no index"
# --no-index guarantees install-time fetches nothing; --no-deps because the
# dependency set was already installed under --require-hashes.
"$V/pip" install --quiet --no-deps --no-index "$WHEEL"
"$V/pip" check || die "pip check failed"

DUCKDB_VERSION="$("$V/python" -c 'import duckdb; print(duckdb.__version__)')"
PINNED="$(grep -oE 'duckdb==[0-9.]+' "$R/source/pyproject.toml" | head -1 | cut -d= -f3)"
[ "$DUCKDB_VERSION" = "$PINNED" ] || die "duckdb $DUCKDB_VERSION != pin $PINNED"

say "5/11 installing release-local DuckDB spatial and the reports' CJK fonts"
mkdir -p "$R/duckdb-extensions"
"$V/python" - "$R/duckdb-extensions" <<'PY'
import sys, duckdb
duckdb.connect(":memory:", config={"extension_directory": sys.argv[1]}).execute("INSTALL spatial")
PY
SPATIAL="$(find "$R/duckdb-extensions" -name 'spatial.duckdb_extension' | head -1)"
[ -f "$SPATIAL" ] || die "spatial extension not installed"
# Pinned by sha256 in the script; the cache spares each release the download.
"$R/source/deploy/install-report-fonts.sh" "$R/report-fonts" \
  "${XDG_CACHE_HOME:-$HOME/.cache}/ghsci/report-fonts" || die "report fonts not installed"

say "6/11 resolving the authoritative code version"
PKG_VERSION="$("$V/python" -c 'from importlib import metadata; print(metadata.version("ghsci"))')"
CODE_VERSION="${COMMIT:0:7}/$PKG_VERSION"
printf 'GHSCI_CODE_VERSION=%s\nGHSCI_REPORTING__FONTS_DIR=%s\n' \
  "$CODE_VERSION" "$R/report-fonts" > "$R/release.env"
# The candidate must be able to name itself. An immutable release has no .git,
# so without release.env every run and incident row records "unknown" — losing
# exactly the revision an incident exists to identify. Assert through the real
# code path, with the env applied the way systemd will apply it.
RESOLVED="$(GHSCI_CODE_VERSION="$CODE_VERSION" "$V/python" -c \
  'from ghsci.code_version import code_version; print(code_version())')"
[ "$RESOLVED" = "$CODE_VERSION" ] || die "code_version resolved to '$RESOLVED'"
case "$RESOLVED" in unknown*|*/unknown) die "code_version is unknown" ;; esac

say "7/11 probing DuckDB geometry storage from the INSTALLED wheel"
# From the wheel, not the source tree: the probe must test the artifact that
# ships. A probe run from `source/` would pass even if packaging dropped it.
( cd "$R" && "$V/python" -m ghsci.tools.duckdb_geometry_probe --in-process \
    --extension-dir "$R/duckdb-extensions" ) || die "geometry probe failed"

say "8/11 building the frontend"
# Built with the host's Node; no version is pinned. The versions go into the
# manifest, so a byte difference between two releases can be traced to them.
# npm keeps compiled code in /tmp/node-compile-cache, which the API can write (it runs
# as this user) and which nothing empties: planted code there would run in the build.
export NODE_DISABLE_COMPILE_CACHE=1
NODE_VERSION="$(node --version)"
NPM_VERSION="$(npm --version)"
cp -a "$R/source/svelte" "$R/web"
# The build reads files outside svelte/ by the repo's layout: vite.config.ts
# reads the shared UI language list at ../src/ghsci/i18n/languages.json. web/
# is a copy beside source/, not svelte/ beside src/, so for the build alone
# ../src resolves into the source tree. Without it every release since #627
# failed here with ENOENT, while CI (which builds in the repo) passed.
ln -s source/src "$R/src"
# npm ci needs package.json AND package-lock.json in its working directory.
#
# NOT --silent on `npm ci`. It suppresses the EUSAGE body, so a lockfile that is
# out of sync with package.json fails the release with no reason attached — the
# actual message ("Missing: @emnapi/core from lock file") is the whole diagnosis,
# and losing it cost a build cycle. That desync happens whenever the lock is
# regenerated on a different platform than it is installed on: npm prunes
# optional dependencies that do not apply to the generating host, and Linux-only
# entries vanish when `npm install` runs on macOS. Regenerate the lock on Linux.
( cd "$R/web" && npm ci --no-audit --no-fund && npm run build --silent ) \
  || die "the frontend failed to build. Nothing was switched — production is
   serving exactly what it was serving before."
rm "$R/src"
# NOTE: no prod-only `npm ci --omit=dev` reinstall. adapter-static output is a
# directory of files with no runtime dependencies — nothing in the release
# executes JavaScript, so the release carries no node_modules at all.
rm -rf "$R/web/node_modules"
[ -f "$R/web/build/index.html" ] || die \
  "no index.html in the build — adapter-static needs fallback:'index.html'"
# Its bills of materials, from the same two locks (deploy/sbom.sh): what this
# release installs and bundles, named by version and hash, kept with it.
bash "$R/source/deploy/sbom.sh" "$R" "$V/uv" || die "could not write the release's SBOM"

say "9/11 digesting the frontend"
# Written before the smoke test because the smoke test checks the served shell
# against it, and before the manifest because the manifest embeds it. One
# implementation, shared with switch.sh, so build and verify cannot drift.
"$V/python" -m ghsci.tools.frontend_assets digest "$R/web/build" \
  > "$R/.frontend-manifest.json" || die "frontend digest failed"
FRONTEND_FILES="$("$V/python" -c \
  "import json;print(json.load(open('$R/.frontend-manifest.json'))['file_count'])")"
INDEX_SHA="$("$V/python" -c \
  "import json;print(json.load(open('$R/.frontend-manifest.json'))['index_html'])")"

say "10/11 smoke-testing the candidate with the source tree renamed away"
# The ONLY proof the wheel and the built frontend are self-sufficient. If either
# still reaches into source/, this is where it shows — not in production.
mv "$R/source" "$R/.source-hidden"
"$V/python" -c 'import ghsci.api.app, ghsci.orchestration.worker' \
  || die "wheel is not self-sufficient"
# The server edition's driver, asserted at BUILD time. release.sh installs
# uv.lock's export with --require-hashes and then the wheel with
# --no-deps --no-index, so anything missing from that lock is missing from the
# release — and a GHSCI_EDITION=server deployment would discover it at startup,
# after the cutover, with the DuckDB data already left behind. Cheap here,
# expensive there.
"$V/python" - <<'PY' || die "the release cannot bring up the Postgres edition.
   Either psycopg is missing from uv.lock's export (it needs --extra
   server) or the adapter's migrations were not packaged (see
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
    GHSCI_STORAGE__REFERENCE_DIR="$SMOKE_DIR/reference" \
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

say "11/11 writing the manifest"
sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
WHEEL_SHA="$(sha "$WHEEL")"
SPATIAL_SHA="$(sha "$SPATIAL")"
# Every migration the release carries, by checksum, and which are destructive
# (deploy/migration_lint.py). deploy.sh compares this with the serving
# release's: a candidate bringing a NEW destructive migration is held until a
# person approves it, because rolling back past it needs a database restore.
"$V/python" "$R/source/deploy/migration_lint.py" report --root "$R/source" \
  > "$R/.migrations.json" || die "could not inventory the release's migrations"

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
    # {"files": {id: sha256}, "destructive": {id: [rules]}} — see
    # deploy/migration_lint.py. Absent from older releases, whose source/
    # tree gives the same answer.
    "migrations": json.loads((r / ".migrations.json").read_text()),
    "locks": {
        "uv_lock": "$(sha "$R/source/uv.lock")",
        "build_requirements": "$(sha "$R/source/build-requirements.lock.txt")",
    },
}
tmp = r / "release-manifest.json.tmp"
tmp.write_text(json.dumps(doc, indent=2) + "\n")
json.loads(tmp.read_text())          # validate before it becomes the manifest
os.replace(tmp, r / "release-manifest.json")
PY
rm -f "$R/.frontend-manifest.json" "$R/.migrations.json"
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
