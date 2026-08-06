-- One-shot data migration: rewrite draft street-network profile
-- "walking" -> "ghsci_pedestrian".
--
-- Before the ghsci_pedestrian profile existed, "walking" was the only
-- pedestrian mode and it carried the published GHSCI (Boeing & Higgs 2022)
-- custom Overpass filter. That filter now lives under the explicit
-- "ghsci_pedestrian" profile (the new default), and "walking" means the pure
-- OSMnx built-in walk filter. Every draft saved before this change therefore
-- intended what is now "ghsci_pedestrian".
--
-- Being a one-shot migration (checksum-tracked by MigrationRunner), a
-- deliberate post-migration "walking" choice is never rewritten — which is
-- why this is NOT a normalize_draft read-boundary rule (that would clobber
-- the new legitimate option on every read, forever).
--
-- NULL drafts and drafts without a street_network section are skipped by the
-- WHERE guard. Immutable config snapshots are intentionally untouched:
-- "walking" still validates and only labels historical results; a new graph
-- build always resolves from a fresh request-body config.
UPDATE projects
SET draft_config_json = json_merge_patch(
    draft_config_json,
    '{"street_network":{"profile":"ghsci_pedestrian"}}'
)
WHERE json_extract_string(draft_config_json, '$.street_network.profile') = 'walking';
