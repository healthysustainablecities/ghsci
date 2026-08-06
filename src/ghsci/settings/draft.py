"""Forward-migration of stored project *drafts* across schema changes.

Drafts are permissive JSON (``projects.draft_config_json``) authored
incrementally, then strict-validated into a ``ProjectConfig`` at apply (and to
compute the freshness hash). When a config field is **renamed or removed**, an
older draft can carry a key the strict (``extra="forbid"``) model now rejects —
which silently turns the project "incomplete". This is NOT backward-compat
(running old + new in parallel); it is a one-time *forward* migration of stale
data, applied at the draft read boundary so existing projects self-heal (the
frontend re-saves the normalized draft on the next edit).

Keep this list tiny and only for genuine renames/removals.
"""

from __future__ import annotations

import json

from ghsci.settings.project_config import ProjectConfig

# Top-level draft keys removed from ``ProjectConfig`` (rename/removal → drop).
# - ``accessibility``: the shared AccessibilityConfig section was removed; its
#   knobs are now per-indicator under ``indicators.overrides`` (modern defaults
#   apply when absent, so dropping it falls back to modern — acceptable).
_OBSOLETE_DRAFT_KEYS: frozenset[str] = frozenset({"accessibility"})

# ``StreetNetworkConfig`` used to expose the transport implementation as user
# intent. The canonical network pipeline now always acquires a PBF and passes
# the same filtered OSM elements through OSMnx, so these backend-selection and
# backend-specific tuning fields no longer exist in the strict public schema.
#
# Keep this an explicit allowlist: recursively dropping every unknown key would
# hide misspellings and make ``extra="forbid"`` ineffective.
_OBSOLETE_STREET_NETWORK_KEYS: frozenset[str] = frozenset(
    {
        "reader",
        "overpass_date",
        "overpass_max_age_days",
        "edge_filter_overrides",
        "overpass_filter_override",
    }
)


def normalize_draft(draft: dict[str, object]) -> dict[str, object]:
    """Drop known obsolete keys so an older draft validates again.

    Malformed sections and unknown keys are intentionally preserved for strict
    validation to report; this is a versioned forward migration, not a general
    sanitizer.

    Returns the same dict (mutated) for convenience; a no-op when clean."""
    for key in _OBSOLETE_DRAFT_KEYS:
        draft.pop(key, None)

    street_network = draft.get("street_network")
    if isinstance(street_network, dict):
        for key in _OBSOLETE_STREET_NETWORK_KEYS:
            street_network.pop(key, None)

    return draft


def project_config_from_stored_json(config_json: str) -> ProjectConfig:
    """Validate persisted config JSON after applying forward migrations.

    Snapshots and queued jobs are immutable audit records, so their stored bytes
    are never rewritten. Reading them through this boundary nevertheless lets a
    workflow created on the previous application version resume after deploy.
    External JSON/YAML imports deliberately do not use this helper and remain
    strict against obsolete fields.
    """
    raw: object = json.loads(config_json)
    if isinstance(raw, dict):
        return ProjectConfig.model_validate(normalize_draft(raw))
    return ProjectConfig.model_validate(raw)
