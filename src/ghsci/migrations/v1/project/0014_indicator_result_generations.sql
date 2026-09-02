-- Atomically published indicator-result generations.
--
-- Result sets remain immutable compute/cache records.  A generation is an
-- immutable manifest of those records, and indicator_result_publication is the
-- single mutable pointer that makes the whole manifest visible in one commit.

CREATE TABLE curated.indicator_result_generation (
    id                  UUID PRIMARY KEY,
    scenario_id         UUID,
    network_mode        TEXT,
    config_snapshot_id  UUID NOT NULL,
    published_at        TIMESTAMP NOT NULL
);

CREATE TABLE curated.indicator_result_generation_member (
    generation_id   UUID NOT NULL,
    indicator_slug  TEXT NOT NULL,
    result_set_id   UUID NOT NULL,
    PRIMARY KEY (generation_id, indicator_slug),
    UNIQUE (generation_id, result_set_id)
);

CREATE TABLE curated.indicator_result_publication (
    scenario_id     UUID,
    network_mode    TEXT,
    generation_id   UUID NOT NULL,
    published_at    TIMESTAMP NOT NULL
);

-- Upgrade existing projects without hiding their current results.  The old
-- serving view is still active at this point and already contains exactly one
-- set per slug/scenario/mode.
INSERT INTO curated.indicator_result_generation
SELECT
    CAST(min(CAST(id AS VARCHAR)) AS UUID) AS generation_id,
    scenario_id,
    network_mode,
    first(config_snapshot_id ORDER BY completed_at DESC, created_at DESC, id DESC)
        AS config_snapshot_id,
    max(COALESCE(completed_at, created_at)) AS published_at
FROM serving.indicator_result_set_v
GROUP BY scenario_id, network_mode;

INSERT INTO curated.indicator_result_generation_member
SELECT generation.id, result.indicator_slug, result.id
FROM curated.indicator_result_generation generation
JOIN serving.indicator_result_set_v result
  ON result.scenario_id IS NOT DISTINCT FROM generation.scenario_id
 AND result.network_mode IS NOT DISTINCT FROM generation.network_mode;

INSERT INTO curated.indicator_result_publication
SELECT scenario_id, network_mode, id, published_at
FROM curated.indicator_result_generation;

CREATE OR REPLACE VIEW serving.indicator_result_set_v AS
SELECT result.*
FROM curated.indicator_result_publication publication
JOIN curated.indicator_result_generation_member member
  ON member.generation_id = publication.generation_id
JOIN curated.indicator_result_set result
  ON result.id = member.result_set_id
WHERE result.status = 'succeeded';
