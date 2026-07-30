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
#     releases/<id>/web/               built frontend (build/ + node_modules/)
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
exec 9>"$LOCK"
flock -n 9 || { echo "another deploy holds $LOCK" >&2; exit 1; }

SRC_REPO="${GHSCI_SOURCE_REPO:-$APP_DIR/source.git}"
COMMIT="$(git -C "$SRC_REPO" rev-parse "$REF")"
ID="${2:-$(date -u +%Y%m%dT%H%M%SZ)-${COMMIT:0:8}}"
R="$APP_DIR/releases/$ID"

[ -e "$R" ] && { echo "release $ID already exists" >&2; exit 1; }
mkdir -p "$R"
# Any failure leaves a half-built candidate that must not be mistaken for a
# usable one, and `switch.sh` refuses anything without a manifest — but remove
# it anyway so `releases/` does not fill with rubble.
trap 'rc=$?; [ $rc -ne 0 ] && rm -rf "$R"; exit $rc' EXIT

say() { echo "==> $*"; }
die() { echo "FAIL: $*" >&2; exit 1; }

say "1/9 materialising source at $COMMIT"
git -C "$SRC_REPO" worktree add --detach "$R/source" "$COMMIT" >/dev/null
git -C "$SRC_REPO" worktree prune >/dev/null 2>&1 || true
# The worktree leaves a .git FILE pointing back into the shared repo. Remove it:
# a release must not be able to resolve its version from a mutable repo that has
# moved on — release.env is the single authority (step 6).
rm -rf "$R/source/.git"

say "2/9 creating venv and installing hash-locked dependencies"
python3 -m venv "$R/venv"
V="$R/venv/bin"
"$V/python" -m pip install --quiet --upgrade pip
"$V/pip" install --quiet --require-hashes -r "$R/source/build-requirements.lock.txt"
"$V/pip" install --quiet --require-hashes -r "$R/source/requirements.lock.txt"

say "3/9 building the wheel (isolation OFF, so nothing resolves at build time)"
# --no-build-isolation is the point: with isolation on, pip fetches the build
# backend itself from the network, outside every hash installed above.
"$V/pip" wheel --quiet --no-deps --no-build-isolation -w "$R" "$R/source"
WHEEL="$(ls "$R"/ghsci-*.whl)"
[ -f "$WHEEL" ] || die "no wheel produced"

say "4/9 installing the wheel with no index"
# --no-index guarantees install-time fetches nothing; --no-deps because the
# dependency set was already installed under --require-hashes.
"$V/pip" install --quiet --no-deps --no-index "$WHEEL"
"$V/pip" check || die "pip check failed"

DUCKDB_VERSION="$("$V/python" -c 'import duckdb; print(duckdb.__version__)')"
PINNED="$(grep -oE 'duckdb==[0-9.]+' "$R/source/pyproject.toml" | head -1 | cut -d= -f3)"
[ "$DUCKDB_VERSION" = "$PINNED" ] || die "duckdb $DUCKDB_VERSION != pin $PINNED"

say "5/9 installing release-local DuckDB spatial"
mkdir -p "$R/duckdb-extensions"
"$V/python" - "$R/duckdb-extensions" <<'PY'
import sys, duckdb
duckdb.connect(":memory:", config={"extension_directory": sys.argv[1]}).execute("INSTALL spatial")
PY
SPATIAL="$(find "$R/duckdb-extensions" -name 'spatial.duckdb_extension' | head -1)"
[ -f "$SPATIAL" ] || die "spatial extension not installed"

say "6/9 resolving the authoritative code version"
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

say "7/9 probing DuckDB geometry storage from the INSTALLED wheel"
# From the wheel, not the source tree: the gate must test the artifact that
# ships. A probe run from `source/` would pass even if packaging dropped it.
( cd "$R" && "$V/python" -m ghsci.tools.duckdb_geometry_probe --in-process \
    --extension-dir "$R/duckdb-extensions" ) || die "geometry probe failed"

say "8/9 building the frontend"
cp -a "$R/source/svelte" "$R/web"
# npm ci needs package.json AND package-lock.json in its working directory.
( cd "$R/web" && npm ci --silent && npm run build --silent )
( cd "$R/web" && rm -rf node_modules && npm ci --omit=dev --silent )

say "9/9 smoke-testing with the source tree renamed away"
# The ONLY proof the wheel and the built frontend are self-sufficient. If either
# still reaches into source/, this is where it shows — not in production.
mv "$R/source" "$R/.source-hidden"
"$V/python" -c 'import ghsci.api.app, ghsci.orchestration.worker' \
  || { mv "$R/.source-hidden" "$R/source"; die "wheel is not self-sufficient"; }
timeout 20 node "$R/web/build" >/dev/null 2>&1 &
NODE_PID=$!
sleep 3
kill -0 "$NODE_PID" 2>/dev/null || { mv "$R/.source-hidden" "$R/source"; die "frontend build does not start standalone"; }
kill "$NODE_PID" 2>/dev/null || true
mv "$R/.source-hidden" "$R/source"

sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
WHEEL_SHA="$(sha "$WHEEL")"
SPATIAL_SHA="$(sha "$SPATIAL")"

say "writing the manifest atomically"
# Built whole in memory and os.replace'd. Appending `sha256sum >> manifest.json`
# would produce a file that is no longer valid JSON, which nothing downstream
# could read — including the switch script's hash re-comparison.
"$V/python" - "$R" <<PY
import json, os, pathlib
r = pathlib.Path("$R")
doc = {
    "release_id": "$ID",
    "commit": "$COMMIT",
    "code_version": "$CODE_VERSION",
    "package_version": "$PKG_VERSION",
    "duckdb_version": "$DUCKDB_VERSION",
    "wheel": {"path": os.path.relpath("$WHEEL", r), "sha256": "$WHEEL_SHA"},
    "spatial": {"path": os.path.relpath("$SPATIAL", r), "sha256": "$SPATIAL_SHA"},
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
echo
echo "switch with: deploy/switch.sh $ID"
