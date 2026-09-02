-- Atomically published indicator-result generations.
-- Immutable manifests plus one replaceable pointer remove the per-slug serving
-- frontier and make current-result reads independent of history size.

CREATE TABLE @curated@.indicator_result_generation (
    id                  UUID NOT NULL PRIMARY KEY,
    project_id          UUID NOT NULL REFERENCES projects(id),
    scenario_id         UUID REFERENCES @catalog@.scenario(id),
    network_mode        TEXT,
    config_snapshot_id  UUID NOT NULL,
    published_at        TIMESTAMPTZ NOT NULL
);

CREATE TABLE @curated@.indicator_result_generation_member (
    project_id      UUID NOT NULL REFERENCES projects(id),
    generation_id   UUID NOT NULL REFERENCES @curated@.indicator_result_generation(id),
    indicator_slug  TEXT NOT NULL REFERENCES @curated@.indicator_definition(slug),
    result_set_id   UUID NOT NULL REFERENCES @curated@.indicator_result_set(id),
    PRIMARY KEY (project_id, generation_id, indicator_slug),
    UNIQUE (project_id, generation_id, result_set_id)
);

CREATE TABLE @curated@.indicator_result_publication (
    project_id      UUID NOT NULL REFERENCES projects(id),
    scenario_id     UUID REFERENCES @catalog@.scenario(id),
    network_mode    TEXT,
    generation_id   UUID NOT NULL REFERENCES @curated@.indicator_result_generation(id),
    published_at    TIMESTAMPTZ NOT NULL
);

CREATE UNIQUE INDEX ux_indicator_result_publication_scope
    ON @curated@.indicator_result_publication (project_id, scenario_id, network_mode)
    NULLS NOT DISTINCT;

-- PostgreSQL does not index referencing FK columns automatically. These keep
-- project deletion, scenario deletion, and manifest validation index-backed.
CREATE INDEX ix_indicator_result_generation_project
    ON @curated@.indicator_result_generation (project_id);
CREATE INDEX ix_indicator_result_generation_scenario
    ON @curated@.indicator_result_generation (scenario_id);
CREATE INDEX ix_indicator_result_generation_member_generation
    ON @curated@.indicator_result_generation_member (generation_id);
CREATE INDEX ix_indicator_result_generation_member_slug
    ON @curated@.indicator_result_generation_member (indicator_slug);
CREATE INDEX ix_indicator_result_generation_member_result_set
    ON @curated@.indicator_result_generation_member (result_set_id);
CREATE INDEX ix_indicator_result_publication_scenario
    ON @curated@.indicator_result_publication (scenario_id);
CREATE INDEX ix_indicator_result_publication_generation
    ON @curated@.indicator_result_publication (generation_id);

-- Preserve the serving state of databases upgraded from the per-slug view.
CREATE TEMP TABLE _indicator_generation_seed ON COMMIT DROP AS
SELECT
    min(id::text)::uuid AS generation_id,
    project_id,
    scenario_id,
    network_mode,
    (array_agg(config_snapshot_id ORDER BY completed_at DESC NULLS LAST,
        created_at DESC, id DESC))[1] AS config_snapshot_id,
    max(COALESCE(completed_at, created_at)) AS published_at
FROM @serving@.indicator_result_set_v
GROUP BY project_id, scenario_id, network_mode;

INSERT INTO @curated@.indicator_result_generation
SELECT generation_id, project_id, scenario_id, network_mode,
       config_snapshot_id, published_at
FROM _indicator_generation_seed;

INSERT INTO @curated@.indicator_result_generation_member
SELECT seed.project_id, seed.generation_id, result.indicator_slug, result.id
FROM _indicator_generation_seed seed
JOIN @serving@.indicator_result_set_v result
  ON result.project_id = seed.project_id
 AND result.scenario_id IS NOT DISTINCT FROM seed.scenario_id
 AND result.network_mode IS NOT DISTINCT FROM seed.network_mode;

INSERT INTO @curated@.indicator_result_publication
SELECT project_id, scenario_id, network_mode, generation_id, published_at
FROM _indicator_generation_seed;

CREATE OR REPLACE VIEW @serving@.indicator_result_set_v
WITH (security_invoker = true) AS
SELECT result.*
FROM @curated@.indicator_result_publication publication
JOIN @curated@.indicator_result_generation_member member
  ON member.project_id = publication.project_id
 AND member.generation_id = publication.generation_id
JOIN @curated@.indicator_result_set result
  ON result.project_id = member.project_id
 AND result.id = member.result_set_id
WHERE result.status = 'succeeded';

GRANT SELECT, INSERT, UPDATE, DELETE ON
    @curated@.indicator_result_generation,
    @curated@.indicator_result_generation_member,
    @curated@.indicator_result_publication
TO ghsci_app;

ALTER TABLE @curated@.indicator_result_generation ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @curated@.indicator_result_generation FOR ALL
    USING (project_id IN (SELECT id FROM projects))
    WITH CHECK (project_id IN (SELECT id FROM projects));

ALTER TABLE @curated@.indicator_result_generation_member ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @curated@.indicator_result_generation_member FOR ALL
    USING (project_id IN (SELECT id FROM projects))
    WITH CHECK (project_id IN (SELECT id FROM projects));

ALTER TABLE @curated@.indicator_result_publication ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @curated@.indicator_result_publication FOR ALL
    USING (project_id IN (SELECT id FROM projects))
    WITH CHECK (project_id IN (SELECT id FROM projects));
