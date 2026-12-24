"""GRDI v1's SHDI and IMR components, from a copy the deployment keeps.

CIESIN's Global Gridded Relative Deprivation Index (https://doi.org/10.7927/3xxe-ap97,
CC BY 4.0), whose SHDI layer derives from Global Data Lab's SHDI v4.0, free for
non-commercial use. NASA serves the files behind a login, so a run does not fetch them:
an operator copies them once to ``<storage.reference_dir>/grdi`` (``docs/DEPLOY.md``).
Without them neither layer is written.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from ghsci.settings.deployment import DeploymentConfig

VERSION = "v1"

#: Each layer's observation key, file and sha256.
LAYERS = {
    "shdi": (
        "povmap-grdi-v1_SHDI.tif",
        "f5993c16aad47a95d4e3d543a7667814f365bf817c5d5134bd322b98e45df551",
    ),
    "imr": (
        "povmap-grdi-v1_IMR.tif",
        "063a767d47b85b760b9bc6c259bc8fda83542392504fcf8f356209670a40e44a",
    ),
}


def directory() -> Path:
    """Where this deployment keeps the files."""
    return DeploymentConfig().storage.reference_dir / "grdi"


def missing_files(root: Path) -> list[str]:
    """The files ``root`` does not hold."""
    return [name for name, _ in LAYERS.values() if not (root / name).is_file()]


def verified(root: Path, layer: str) -> Path:
    """The file of ``layer`` (a key of ``LAYERS``) under ``root``. A file that is not
    GRDI v1's raises ``ValueError``: its values would pass for deprivation."""
    name, digest = LAYERS[layer]
    with (root / name).open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise ValueError(
                f"{root / name} is not GRDI {VERSION}'s file (its sha256 differs); "
                "copy it again (docs/DEPLOY.md)"
            )
    return root / name
