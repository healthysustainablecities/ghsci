#!/usr/bin/env bash
# Install the reports' Chinese and Japanese fonts into <dir>.
#
#     deploy/install-report-fonts.sh <dir> [<cache dir>]
#
# Noto Sans SC, TC and JP (Regular and Bold) from notofonts/noto-cjk, at one
# commit, each checked against its pinned sha256, with their licence (SIL Open
# Font License 1.1). They are the static, region-specific OTFs: the families the
# report's font stacks name (ghsci.reports.view FONT_STACKS), as separate
# Regular and Bold faces. About 38 MB.
#
# Idempotent: a file already in <dir> (or in <cache dir>) with the right digest
# is used as it is; anything else is fetched again and refused unless it
# matches. release.sh installs them into each release and points
# GHSCI_REPORTING__FONTS_DIR at them; CI's report job installs them the same
# way. Without them a report in ja, zh or zh-Hant is refused, never printed
# with missing glyphs.
set -euo pipefail

DEST="${1:?usage: install-report-fonts.sh <dir> [<cache dir>]}"
CACHE="${2:-}"
SOURCE="https://raw.githubusercontent.com/notofonts/noto-cjk/165c01b46ea533872e002e0785ff17e44f6d97d8"
FONTS=(  # <path in noto-cjk> <sha256>
  "Sans/SubsetOTF/JP/NotoSansJP-Regular.otf dff723ba59d57d136764a04b9b2d03205544f7cd785a711442d6d2d085ac5073"
  "Sans/SubsetOTF/JP/NotoSansJP-Bold.otf 1b0edfb500b73a4fa8a4fcaae1bbbd403994e08e73e3e0da37e70d3853f42c5f"
  "Sans/SubsetOTF/SC/NotoSansSC-Regular.otf faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9"
  "Sans/SubsetOTF/SC/NotoSansSC-Bold.otf c6cb5a93abaa9edc8ee7463b7ebb7f42d618d40e6ed2f7a5371c97b0b64767c0"
  "Sans/SubsetOTF/TC/NotoSansTC-Regular.otf 5bab0cb3c1cf89dde07c4a95a4054b195afbcfe784d69d75c340780712237537"
  "Sans/SubsetOTF/TC/NotoSansTC-Bold.otf 55420b259eb119bf5f2a0aadba10cf9d736c12d64ab93e78546d69ef5f43558b"
  "LICENSE 6a73f9541c2de74158c0e7cf6b0a58ef774f5a780bf191f2d7ec9cc53efe2bf2"
)

digest() {
  if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

mkdir -p "$DEST"
[ -z "$CACHE" ] || mkdir -p "$CACHE"
for entry in "${FONTS[@]}"; do
  path="${entry% *}" sha="${entry#* }"
  name="$(basename "$path")"
  [ "$name" = LICENSE ] && name="NotoSansCJK-LICENSE"
  target="$DEST/$name"
  if [ -f "$target" ] && [ "$(digest "$target")" = "$sha" ]; then
    continue
  fi
  if [ -n "$CACHE" ] && [ -f "$CACHE/$name" ] && [ "$(digest "$CACHE/$name")" = "$sha" ]; then
    cp "$CACHE/$name" "$target.partial"
  else
    curl -sSfL --retry 3 -o "$target.partial" "$SOURCE/$path"
  fi
  got="$(digest "$target.partial")"
  if [ "$got" != "$sha" ]; then
    rm -f "$target.partial"
    echo "install-report-fonts: $name has sha256 $got, expected $sha" >&2
    exit 1
  fi
  [ -z "$CACHE" ] || cp "$target.partial" "$CACHE/$name"
  mv "$target.partial" "$target"
done
echo "report fonts installed in $DEST"
