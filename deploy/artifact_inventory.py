"""Publish the retained artifact set only after its encrypted copy succeeds."""

from __future__ import annotations

import configparser
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DIGEST = r"[0-9a-f]{64}"
PATH = re.compile(
    rf"(?:[\da-f-]+/(?:grid/{DIGEST}\.tif|rasters/{DIGEST}\.(?:json|scope\.tif)"
    rf"|reports/[\da-f-]+/[\w.-]+\.pdf)"
    rf"|city_snapshots/[\da-f-]+/(?:[\da-f-]+\.json|sha256/{DIGEST}))"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def inventory(root: Path) -> dict[str, str]:
    """Grid digests name values, not bytes. Avoid rereading every large grid."""
    files = {}
    for pattern in (
        "*/grid/*.tif",
        "*/rasters/*.json",
        "*/rasters/*.scope.tif",
        "*/reports/*/*.pdf",
        "city_snapshots/*/[0-9a-f]*.json",
    ):
        for path in root.glob(pattern):
            if path.name.startswith("."):
                continue
            name = path.relative_to(root).as_posix()
            if not PATH.fullmatch(name) or path.resolve() != path or not path.is_file():
                raise ValueError(f"invalid artifact: {name}")
            files[name] = "" if path.parent.name == "grid" else sha256(path)
            if name.startswith("city_snapshots/"):
                for item in json.loads(path.read_bytes())["files"]:
                    digest = item["sha256"]
                    if not re.fullmatch(DIGEST, digest):
                        raise ValueError(f"invalid snapshot digest in {name}")
                    member = path.parent / "sha256" / digest
                    if not member.is_file() or member.resolve() != member:
                        raise ValueError(f"missing snapshot member: {digest}")
                    files[member.relative_to(root).as_posix()] = digest
    return files


def read(raw: str, *, since: float = 0, until: float | None = None) -> dict[str, str]:
    doc = json.loads(raw)
    if not since <= doc["created"] <= (time.time() if until is None else until) + 60:
        raise ValueError("artifact inventory outside recovery window")
    files: dict[str, str] = doc["files"]
    for name, digest in files.items():
        if not PATH.fullmatch(name) or not re.fullmatch(
            "" if "/grid/" in name else DIGEST, digest
        ):
            raise ValueError(f"invalid inventory entry: {name}")
    return files


def publish(root: Path, rclone: list[str]) -> None:
    root = root.resolve(strict=True)
    created = int(time.time())
    files = inventory(root)
    with tempfile.TemporaryDirectory() as tmp:
        listing = Path(tmp) / "files"
        listing.write_text("".join(f"{name}\n" for name in files))
        subprocess.run(
            [
                *rclone,
                "copy",
                "--ignore-existing",
                f"--files-from={listing}",
                "data:",
                "grid:",
            ],
            check=True,
        )
        # rclone silently skips a --files-from entry pruned during the copy.
        # Leave the last successful inventory in place and retry next time.
        for name in files:
            if not (root / name).is_file():
                raise FileNotFoundError(name)
        record = Path(tmp) / "inventory.json"
        record.write_text(json.dumps({"created": created, "files": files}))
        for label in (str(created), "latest"):
            subprocess.run(
                [
                    *rclone,
                    "copyto",
                    "--ignore-times",
                    str(record),
                    f"grid:inventory/{label}.json",
                ],
                check=True,
            )


if __name__ == "__main__":
    if sys.argv[1:] == ["list"]:
        sys.stdout.writelines(f"{name}\n" for name in read(sys.stdin.read()))
    elif sys.argv[1:] == ["publish"]:
        import backup_config as bc

        config = configparser.ConfigParser(interpolation=None)
        config.read(bc.RCLONE_CONF)
        publish(
            Path(config["data"]["remote"]),
            [str(bc.WRAPPER), "/usr/bin/rclone", f"--config={bc.RCLONE_CONF}"],
        )
    else:
        sys.exit("usage: artifact_inventory.py publish|list")
