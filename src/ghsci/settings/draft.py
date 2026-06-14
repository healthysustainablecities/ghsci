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

# Top-level draft keys removed from ``ProjectConfig`` (rename/removal → drop).
# - ``accessibility``: the shared AccessibilityConfig section was removed; its
#   knobs are now per-indicator under ``indicators.overrides`` (modern defaults
#   apply when absent, so dropping it falls back to modern — acceptable).
_OBSOLETE_DRAFT_KEYS: frozenset[str] = frozenset({"accessibility"})


def normalize_draft(draft: dict[str, object]) -> dict[str, object]:
    """Drop obsolete top-level keys so a pre-rename draft validates again.
    Returns the same dict (mutated) for convenience; a no-op when clean."""
    for key in _OBSOLETE_DRAFT_KEYS:
        draft.pop(key, None)
    return draft
