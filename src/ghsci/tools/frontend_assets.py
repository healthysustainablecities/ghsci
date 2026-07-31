"""Digest, publish and garbage-collect the built frontend's immutable assets.

``/opt/ghsci/current`` flips atomically; browser sessions do not. A tab holding
the previous ``index.html`` that lazy-loads a route chunk seconds after the flip
asks for a filename the new release does not contain, gets a 404, and the running
UI breaks. So the hashed assets do not live inside the release at all — they are
published into a shared, append-only store that nginx serves, and old chunks stay
resolvable for as long as a tab might plausibly still be open.

Vite filenames are content-derived, but the hash is truncated and not
cryptographic, so the *name* is not an integrity boundary. The SHA-256 checks
here are. A file already present in the store is never trusted on the strength of
its name: it is compared byte-for-byte, and a mismatch fails the deployment.

**One implementation, two callers.** ``release.sh`` computes the digest at build
time and ``switch.sh`` publishes and verifies against it. They must agree exactly,
so both run this module — which is why it ships in the wheel rather than living in
``deploy/`` (the same reason ``duckdb_geometry_probe`` does).

Subcommands::

    digest  <build-dir>                     -> manifest fragment on stdout
    verify  <build-dir> --manifest <file>   -> re-derive and compare
    publish <build-dir> <store> --manifest <file>
    gc      <store> --releases <dir> [--keep-days N]

Dependency contract: standard library only. ``switch.sh`` runs this from the
release venv before the app is known to work.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

# Bumped when the framing below changes. A stored digest computed under a
# different algorithm must not silently compare equal to one computed now.
ALGORITHM = "ghsci-frontend-tree-v1"

# Only this subtree is content-addressed and therefore publishable. Everything
# else in the build (index.html, favicon, robots.txt) is release-scoped and is
# served from the release directory by the app itself.
IMMUTABLE_PREFIX = "_app/immutable/"

# How long an unreferenced asset survives after the last release that named it
# was pruned. Must exceed the longest realistic open-tab lifetime — a laptop
# suspended over a long weekend is the case that matters. 7-30 days is the sane
# band; below ~7 this stops protecting the thing it exists to protect.
DEFAULT_KEEP_DAYS = 14

_CHUNK = 1024 * 1024


class AssetError(RuntimeError):
    """A digest, publication or collection invariant was violated."""


# --- digesting ---------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _walk_regular_files(root: Path) -> Iterator[tuple[str, Path]]:
    """Yield ``(relative_posix_path, absolute_path)`` for every regular file.

    Symlinks are rejected rather than skipped or followed. A skipped symlink
    would leave the digest silently blind to it; a followed one would let a link
    outside the build tree contribute bytes the manifest claims to cover.
    """
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        for name in sorted(dirnames):
            if (here / name).is_symlink():
                raise AssetError(f"symlinked directory in build tree: {here / name}")
        for name in sorted(filenames):
            absolute = here / name
            if absolute.is_symlink():
                raise AssetError(f"symlink in build tree: {absolute}")
            mode = absolute.lstat().st_mode
            if not stat.S_ISREG(mode):
                raise AssetError(f"not a regular file: {absolute}")
            yield absolute.relative_to(root).as_posix(), absolute


def build_manifest(build_dir: Path) -> dict[str, object]:
    """Digest the whole build tree and index its publishable assets.

    The tree digest is framed so no two different trees can collide by
    re-splitting the same bytes: every field is length-prefixed or fixed-width,
    and the file count is bound into the digest, so a truncated walk cannot
    produce a prefix that happens to match.
    """
    build_dir = build_dir.resolve()
    if not (build_dir / "index.html").is_file():
        raise AssetError(
            f"{build_dir} has no index.html — expected adapter-static output"
        )

    entries: list[tuple[bytes, int, str]] = []
    immutable: dict[str, str] = {}
    for relative, absolute in _walk_regular_files(build_dir):
        content = _sha256_file(absolute)
        entries.append((relative.encode("utf-8"), absolute.stat().st_size, content))
        if relative.startswith(IMMUTABLE_PREFIX):
            immutable[relative] = content

    # Sort by the ENCODED path. Sorting decoded strings would order by code
    # point, which differs across locales and normalisation forms; bytes do not.
    entries.sort(key=lambda item: item[0])

    tree = hashlib.sha256()
    tree.update(ALGORITHM.encode("ascii"))
    tree.update(len(entries).to_bytes(8, "big"))
    for path_bytes, size, content in entries:
        tree.update(len(path_bytes).to_bytes(8, "big"))
        tree.update(path_bytes)
        tree.update(size.to_bytes(8, "big"))
        tree.update(bytes.fromhex(content))

    return {
        "algorithm": ALGORITHM,
        "tree_digest": tree.hexdigest(),
        "file_count": len(entries),
        # Called out separately from the tree digest because two consumers need
        # this one file on its own: the release smoke test, asking "is the shell
        # this server returns the shell we built", and the public monitor, asking
        # the same question of the live host. Neither can re-walk the tree.
        "index_html": _sha256_file(build_dir / "index.html"),
        "immutable": dict(sorted(immutable.items())),
    }


def _load_manifest(path: Path) -> dict[str, object]:
    document = json.loads(path.read_text())
    frontend = document.get("frontend") if "frontend" in document else document
    if not isinstance(frontend, dict):
        raise AssetError(f"{path} has no usable frontend manifest section")
    algorithm = frontend.get("algorithm")
    if algorithm != ALGORITHM:
        raise AssetError(
            f"{path} was written by {algorithm!r}, this build speaks {ALGORITHM!r} — "
            "re-run the release rather than comparing across algorithms"
        )
    return frontend


def verify_build(build_dir: Path, manifest_path: Path) -> dict[str, object]:
    expected = _load_manifest(manifest_path)
    actual = build_manifest(build_dir)
    if actual["tree_digest"] != expected["tree_digest"]:
        raise AssetError(
            f"frontend tree digest mismatch for {build_dir}\n"
            f"  manifest: {expected['tree_digest']} ({expected['file_count']} files)\n"
            f"  on disk:  {actual['tree_digest']} ({actual['file_count']} files)"
        )
    return actual


# --- publication -------------------------------------------------------------


def _assert_no_symlink_components(root: Path, relative: str) -> None:
    """Refuse to write through a symlinked path component.

    Checked per component rather than by comparing ``resolve()`` to the root: a
    link pointing *back inside* the store would survive that comparison while
    still meaning a write lands somewhere the caller did not name.
    """
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            raise AssetError(f"symlink in store path: {current}")


def _publish_one(source: Path, store: Path, relative: str, expected: str) -> str:
    """Return ``"present"``, ``"published"`` — or raise.

    Verification happens against the bytes that were actually written, not the
    bytes that were meant to be, so a short write or a full disk fails here
    rather than becoming a corrupt asset served for a year under an immutable
    cache header.
    """
    _assert_no_symlink_components(store, relative)
    target = store / relative

    if target.exists():
        found = _sha256_file(target)
        if found != expected:
            raise AssetError(
                f"asset store already holds different bytes for {relative}\n"
                f"  store:  {found}\n"
                f"  build:  {expected}\n"
                "Filenames are content-derived but their hash is truncated and "
                "not cryptographic, so this is a real collision or corruption — "
                "not something to overwrite."
            )
        return "present"

    target.parent.mkdir(parents=True, exist_ok=True)
    # Temp file in the destination directory so the rename is same-filesystem
    # and therefore atomic; a reader either sees no file or the complete one.
    handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".publish-")
    temp = Path(temp_name)
    try:
        digest = hashlib.sha256()
        with os.fdopen(handle, "wb") as out, source.open("rb") as src:
            while chunk := src.read(_CHUNK):
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if digest.hexdigest() != expected:
            raise AssetError(
                f"wrote {relative} but its bytes hash to {digest.hexdigest()}, "
                f"not the manifest's {expected}"
            )
        # World-readable: nginx reads the store as its own user, and the store
        # holds public web assets only. Releases keep their 0640 hardening.
        os.chmod(temp, 0o644)
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return "published"


def publish(build_dir: Path, store: Path, manifest_path: Path) -> dict[str, int]:
    """Publish every immutable asset into the shared store, verified.

    Runs *before* the release symlink flips, so a failure here leaves the old
    release serving and nothing half-published.

    ``adapter-static`` writes each asset's ``.gz``/``.br`` sibling beside it,
    inside ``_app/immutable/``, so the manifest already carries them as
    first-class entries with their own digests. nginx serves them via
    ``gzip_static``, which means they are served bytes and must be verified —
    and they are, by being ordinary manifest entries. No special-casing.
    """
    frontend = _load_manifest(manifest_path)
    verify_build(build_dir, manifest_path)
    immutable = frontend["immutable"]
    assert isinstance(immutable, dict)

    store.mkdir(parents=True, exist_ok=True)
    counts = {"published": 0, "present": 0}
    for relative, expected in sorted(immutable.items()):
        counts[_publish_one(build_dir / relative, store, relative, expected)] += 1
    return counts


def verify_store(store: Path, manifest_path: Path) -> int:
    """Confirm the store can actually serve this release before the flip."""
    frontend = _load_manifest(manifest_path)
    immutable = frontend["immutable"]
    assert isinstance(immutable, dict)
    missing: list[str] = []
    wrong: list[str] = []
    for relative, expected in sorted(immutable.items()):
        target = store / relative
        if not target.is_file():
            missing.append(relative)
        elif _sha256_file(target) != expected:
            wrong.append(relative)
    if missing or wrong:
        raise AssetError(
            f"asset store cannot serve this release: {len(missing)} missing, "
            f"{len(wrong)} corrupt\n"
            + "\n".join(f"  missing: {name}" for name in missing[:10])
            + "\n".join(f"  corrupt: {name}" for name in wrong[:10])
        )
    return len(immutable)


# --- garbage collection ------------------------------------------------------


def _referenced_assets(releases_dir: Path) -> set[str]:
    """Every asset named by any release still on disk.

    Marking reads the retained releases, never the store's own mtimes: an old
    chunk reused unchanged by a recent build keeps its original mtime, so an
    mtime sweep would delete a file that is still referenced.
    """
    referenced: set[str] = set()
    for manifest in sorted(releases_dir.glob("*/release-manifest.json")):
        try:
            frontend = _load_manifest(manifest)
        except (AssetError, json.JSONDecodeError, OSError):
            # A release with no frontend section predates this scheme (or is
            # mid-write). Skipping it is safe for correctness — it can only
            # cause us to retain more than strictly necessary.
            continue
        immutable = frontend.get("immutable", {})
        if isinstance(immutable, dict):
            referenced.update(immutable)
    return referenced


def collect(
    store: Path, releases_dir: Path, keep_days: int = DEFAULT_KEEP_DAYS, *, apply: bool
) -> list[str]:
    """Delete assets no retained release names and no tab plausibly still holds."""
    if not store.is_dir():
        return []
    referenced = _referenced_assets(releases_dir)
    cutoff = time.time() - keep_days * 86400
    doomed: list[str] = []

    immutable_root = store / IMMUTABLE_PREFIX.rstrip("/")
    for dirpath, _dirnames, filenames in os.walk(immutable_root, followlinks=False):
        for name in filenames:
            absolute = Path(dirpath) / name
            relative = absolute.relative_to(store).as_posix()
            # Belt and braces: os.walk under immutable_root cannot escape it
            # without a symlink, and symlinks are not followed — but a delete
            # loop is the wrong place to rely on that reasoning alone.
            if not relative.startswith(IMMUTABLE_PREFIX):
                raise AssetError(f"refusing to collect outside the store: {absolute}")
            if absolute.is_symlink():
                raise AssetError(f"symlink in asset store: {absolute}")
            if relative in referenced or absolute.lstat().st_mtime > cutoff:
                continue
            doomed.append(relative)

    if apply:
        for relative in doomed:
            (store / relative).unlink(missing_ok=True)
    return sorted(doomed)


# --- cli ---------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_digest = sub.add_parser("digest", help="digest a build tree")
    p_digest.add_argument("build_dir", type=Path)

    p_verify = sub.add_parser("verify", help="re-derive and compare a build tree")
    p_verify.add_argument("build_dir", type=Path)
    p_verify.add_argument("--manifest", type=Path, required=True)

    p_publish = sub.add_parser("publish", help="publish assets into the shared store")
    p_publish.add_argument("build_dir", type=Path)
    p_publish.add_argument("store", type=Path)
    p_publish.add_argument("--manifest", type=Path, required=True)

    p_store = sub.add_parser("verify-store", help="can the store serve this release?")
    p_store.add_argument("store", type=Path)
    p_store.add_argument("--manifest", type=Path, required=True)

    p_gc = sub.add_parser("gc", help="mark-and-sweep unreferenced assets")
    p_gc.add_argument("store", type=Path)
    p_gc.add_argument("--releases", type=Path, required=True)
    p_gc.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS)
    p_gc.add_argument(
        "--apply", action="store_true", help="delete (default is a dry run)"
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "digest":
            json.dump(build_manifest(args.build_dir), sys.stdout, indent=2)
            sys.stdout.write("\n")
        elif args.command == "verify":
            result = verify_build(args.build_dir, args.manifest)
            print(f"frontend ok: {result['file_count']} files")
        elif args.command == "publish":
            counts = publish(args.build_dir, args.store, args.manifest)
            print(
                f"assets: {counts['published']} published, "
                f"{counts['present']} already present"
            )
        elif args.command == "verify-store":
            print(f"store serves {verify_store(args.store, args.manifest)} assets")
        elif args.command == "gc":
            doomed = collect(
                args.store, args.releases, args.keep_days, apply=args.apply
            )
            verb = "deleted" if args.apply else "would delete"
            print(f"{verb} {len(doomed)} unreferenced assets")
            for relative in doomed:
                print(f"  {relative}")
    except AssetError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
