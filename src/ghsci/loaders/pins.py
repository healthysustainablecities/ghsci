"""The one rule that turns stored pins into the sources a loader step reuses."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from pydantic import ValidationError

from ghsci._hashing import tagged_digest
from ghsci.cache.sources import SourceCatalog
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.types import ResolvedSource


class SourcePinUnavailable(ValueError):
    """A pinned source exists but its resolved identity was not stored."""

    error_code = "source_pin_unavailable"

    def __init__(self, dataset: str, detail: str) -> None:
        super().__init__(f"{dataset}: {detail}")
        self.dataset = dataset
        # Merged into the incident's diagnostic context, from which the failure
        # UI reads which source is gone (``FailedStep.dataset``).
        self.context = {"dataset": dataset}


def require_held(dataset: str, wanted: Iterable[str], held: Iterable[str]) -> None:
    """Raise ``SourcePinUnavailable`` unless every id of a pinned snapshot is still
    ``held`` by the service that serves it (a withdrawn scene, say)."""
    missing = sorted(set(wanted) - set(held))
    if missing:
        shown = ", ".join(missing[:3]) + (", ..." if len(missing) > 3 else "")
        raise SourcePinUnavailable(
            dataset,
            f"{len(missing)} pinned item(s) are no longer served ({shown}); "
            "check for updates to select the current ones",
        )


def pinned_sources_for(
    *,
    catalog: SourceCatalog | None,
    project_id: str,
    loader_role: str,
    selectors: Mapping[str, str],
    mode: SourceUpdateMode,
) -> dict[str, ResolvedSource]:
    """Pins to reuse, per part. Empty when checking for updates or no catalog."""
    if catalog is None or mode != "use_available":
        return {}
    found: dict[str, ResolvedSource] = {}
    for pin in catalog.list_project_sources(project_id, loader_role):
        if selectors.get(pin.source_part) != pin.source_key:
            continue
        if pin.resolved_json is None:
            raise SourcePinUnavailable(
                pin.source_part or loader_role,
                "the pinned source was saved without its identity; "
                "check for updates to select it again",
            )
        try:
            found[pin.source_part] = ResolvedSource.model_validate_json(
                pin.resolved_json
            )
        except ValidationError as exc:
            raise SourcePinUnavailable(
                loader_role, "the stored pin could not be read"
            ) from exc
    return found


def step_identity(resolved: Mapping[str, ResolvedSource]) -> str:
    """One identity for a step's sources; a lone unnamed part is its own identity."""
    if list(resolved) == [""]:
        return resolved[""].identity_sha256
    return tagged_digest(
        "source_parts_v1",
        [(part, resolved[part].identity_sha256) for part in sorted(resolved)],
    )
