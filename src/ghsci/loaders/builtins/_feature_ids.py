"""Deterministic feature-id derivation — the single audit point for the uuid5
scheme every builtin loader uses to id its emitted features.

The id MUST be stable across re-applies: it is what scenarios and lineage pin to,
and the repository's retire-then-insert relies on the client supplying the same
id for the same logical feature. So the namespace-string format lives here once,
not copy-pasted per loader (where a typo or reordering would silently re-key
every feature — the failure mode CLAUDE.md flags for the pixel-id offset).
"""

from __future__ import annotations

from uuid import NAMESPACE_DNS, uuid5

from ghsci.storage.ids import FeatureId


def feature_id_for(
    feature_type_id: object, source_id: object, source_record_ref: object
) -> FeatureId:
    """Stable ``FeatureId`` keyed by (feature_type, source, source_record_ref).

    Byte-identical to the prior per-loader inline
    ``FeatureId(uuid5(NAMESPACE_DNS, f"ghsci.feature|{feature_type_id}|{source_id}|{record_ref}"))``
    — callers pass the same three values they used to interpolate.

    ponytail: one SHA-1 + f-string per emitted feature (~1.6M/apply at metro
    scale, attributed to derive_and_filter). It is the identity contract, so
    leave it; if a profile ever shows it hot, batch-vectorize the digest over
    columnar arrays rather than caching per-row."""
    return FeatureId(
        uuid5(
            NAMESPACE_DNS,
            f"ghsci.feature|{feature_type_id}|{source_id}|{source_record_ref}",
        )
    )
