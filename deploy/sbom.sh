#!/usr/bin/env bash
# A release's software bills of materials, CycloneDX 1.5, in <release>/sbom/:
#
#   python.cdx.json    uv.lock, the server extra: every package the release
#                      installs, with the hashes it installs them by
#   frontend.cdx.json  svelte/package-lock.json, everything `npm ci` installs to
#                      build the SPA: what it bundles has scope "required", the
#                      build tools "optional" and the cdx:npm:package:development
#                      property. Not `--omit dev`: in lockfile-only mode npm then
#                      drops runtime packages a dev tool also reaches (clsx, npm
#                      11), and the build tools ran on the box too.
#   SHA256SUMS         both files' digests
#
# Each comes from the lock the release was built from, by the tool that owns that
# lock (uv export, npm sbom), so the SBOM names exactly what the hash-checked
# install put in place. Neither needs the network or an installed tree. release.sh
# calls it once the frontend is built; the release is then made read-only with it.
#
#     deploy/sbom.sh <release-dir> <uv>
set -euo pipefail

R="${1:?usage: sbom.sh <release-dir> <uv>}"
UV="${2:?usage: sbom.sh <release-dir> <uv>}"
out="$R/sbom"
mkdir -p "$out"

(cd "$R/source" && "$UV" export --frozen --quiet --format cyclonedx1.5 \
	--no-dev --extra server -o "$out/python.cdx.json")
(cd "$R/source/svelte" && npm sbom --package-lock-only \
	--sbom-format cyclonedx --sbom-type application) >"$out/frontend.cdx.json"
(cd "$out" && shasum -a 256 python.cdx.json frontend.cdx.json >SHA256SUMS)
