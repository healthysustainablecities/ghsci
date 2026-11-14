"""Whether the installed packages satisfy what ghsci declares.

A checkout pulled after a dependency bump runs on the old packages until the
environment is synced: the code then fails deep inside a request (an import that
the new version added, a changed signature) with a 500. Checking at startup turns
that into one message naming each package and the command that fixes it.

The requirements are read from where they are current. An editable install (a
source checkout) reads its ``pyproject.toml``: the installed metadata keeps the
requirements of the last sync, so it would agree with the stale packages. A
regular install (the container image) reads its own metadata, which was built
from the same ``pyproject.toml`` as the code.

Core requirements must be installed and in range; an optional extra's requirement
is checked only when its package is installed (a test or server extra that is not
installed is not an error).
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Iterable
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from packaging.requirements import Requirement

PACKAGE = "ghsci"

_EXTRA = re.compile(r'extra == "([^"]+)"')

SYNC_COMMAND = "uv sync --locked"
"""The fix, without extras: the message adds the ones the environment uses."""


def declared_requirements(package: str = PACKAGE) -> list[str]:
    """The requirement strings ``package`` declares, in ``Requires-Dist`` form
    (an extra's requirement carries ``; extra == "<name>"``)."""
    source = _editable_source(package)
    if source is not None and (source / "pyproject.toml").is_file():
        project = tomllib.loads((source / "pyproject.toml").read_text())["project"]
        requirements = list(project.get("dependencies", []))
        for extra, extras in project.get("optional-dependencies", {}).items():
            requirements += [f'{r}; extra == "{extra}"' for r in extras]
        return requirements
    return list(metadata.requires(package) or [])


def unmet_requirements(
    requirements: Iterable[str],
    installed_version: Callable[[str], str | None] | None = None,
) -> list[str]:
    """One line per requirement the environment does not meet: a core package
    missing or out of range, or an installed extra's package out of range."""
    version_of = installed_version or _installed_version
    unmet: list[str] = []
    for text in requirements:
        requirement = Requirement(text)
        core = _applies(requirement, extra="")
        extra = _EXTRA.search(str(requirement.marker))
        if not core and not (extra and _applies(requirement, extra=extra[1])):
            continue
        version = version_of(requirement.name)
        if version is None:
            if core:
                unmet.append(f"{requirement.name}: not installed")
            continue
        if not requirement.specifier.contains(version, prereleases=True):
            spec = str(requirement.specifier)
            unmet.append(f"{requirement.name}: {version} installed, needs {spec}")
    return unmet


def check_installed_requirements(package: str = PACKAGE) -> None:
    """Raise ``RuntimeError`` naming every unmet requirement and the command that
    syncs the environment."""
    unmet = unmet_requirements(declared_requirements(package))
    if unmet:
        raise RuntimeError(
            "The Python environment does not match what ghsci requires:\n  "
            + "\n  ".join(unmet)
            + f"\nSync it with `{SYNC_COMMAND}` (add the extras you use, such as "
            "`--extra server`) and start again."
        )


def _applies(requirement: Requirement, *, extra: str) -> bool:
    """Whether ``requirement`` applies here, with ``extra`` ("" for none)."""
    marker = requirement.marker
    return marker is None or marker.evaluate({"extra": extra})


def _installed_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _editable_source(package: str) -> Path | None:
    """The source directory of an editable install of ``package`` (PEP 610's
    ``direct_url.json``), or None for a regular install."""
    try:
        text = metadata.distribution(package).read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    if not text:
        return None
    direct = json.loads(text)
    if not direct.get("dir_info", {}).get("editable"):
        return None
    return Path(url2pathname(urlsplit(direct["url"]).path))
