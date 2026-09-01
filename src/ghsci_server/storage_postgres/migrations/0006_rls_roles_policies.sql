-- 0006 — runtime role + fail-closed row-level security (v2 README D3).
--
-- What this delivers, and the two deliberate deltas from the D3 sketch:
--
-- * `ghsci_app` is the runtime pool role: NOBYPASSRLS, no DDL (it owns
--   nothing), row access only through the policies below. Nothing connects as
--   it until a deployment sets the app DSN — this migration is inert for the
--   privileged role every current deployment uses.
-- * No `ghsci_migrator` CREATE ROLE. The migrator IS whatever privileged role
--   runs bootstrap today; a migration cannot mint a login role usefully (it
--   cannot set its password), so role provisioning stays a deploy step.
-- * ENABLE, not FORCE, ROW LEVEL SECURITY. FORCE also filters the table
--   OWNER — the single-tenant deployments this ships to connect as the owner
--   and would go dark at deploy. `ghsci_app` is a non-owner, so ENABLE fully
--   filters it; FORCE is the multi-user go-live flip, together with the
--   worker/system-principal design (§11.G).
--
-- The tenant key is the `ghsci.principal` transaction-local GUC the adapter
-- already binds (`_connection.py`). Policies read it through a scalar
-- subquery so the planner evaluates it once per statement (InitPlan), and
-- NULLIF makes the unset and blank cases identical: NULL principal matches
-- nothing — fail closed, no 22P02.
--
-- Unowned rows (owner_id IS NULL, the disabled-auth era) stay visible to any
-- AUTHENTICATED principal — `adopt_unowned_projects` runs UPDATE .. WHERE
-- owner_id IS NULL at first login and must see them — but never to a
-- connection with no principal at all.

-- 1. The runtime role. Cluster-global, so two deployments (or two parallel
-- test schemas) bootstrapping at once race here: the per-deployment advisory
-- lock in bootstrap() does not serialise them, so this takes a fixed-key lock
-- of its own, and still swallows both error shapes a lost race can surface.
DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('ghsci_app_role', 0));
    BEGIN
        CREATE ROLE ghsci_app NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOBYPASSRLS LOGIN;
    EXCEPTION
        WHEN duplicate_object THEN NULL;
        WHEN unique_violation THEN NULL;
    END;
END $$;

-- 2. Grants: row DML only, per schema. No DDL grants anywhere — the app role
-- cannot alter what it does not own. DEFAULT PRIVILEGES cover tables a later
-- migration (run by the owning role) adds. There are no sequences to grant:
-- every key is an application-minted UUID.
GRANT USAGE ON SCHEMA @global@, @catalog@, @curated@, @serving@ TO ghsci_app;
GRANT SELECT, INSERT, UPDATE, DELETE
    ON ALL TABLES IN SCHEMA @global@, @catalog@, @curated@ TO ghsci_app;
GRANT SELECT ON ALL TABLES IN SCHEMA @serving@ TO ghsci_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA @global@
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ghsci_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA @catalog@
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ghsci_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA @curated@
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ghsci_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA @serving@
    GRANT SELECT ON TABLES TO ghsci_app;

-- 3. Serving views must run as the QUERYING role. A plain view executes with
-- its owner's privileges, and the owner is the RLS-exempt migrator — without
-- this, `ghsci_app` reading `feature_v` would see every tenant's rows.
ALTER VIEW @serving@.feature_v SET (security_invoker = true);
ALTER VIEW @serving@.observation_current_v SET (security_invoker = true);
ALTER VIEW @serving@.indicator_definition_v SET (security_invoker = true);
ALTER VIEW @serving@.indicator_input_v SET (security_invoker = true);
ALTER VIEW @serving@.indicator_result_set_v SET (security_invoker = true);
ALTER VIEW @serving@.indicator_result_current_v SET (security_invoker = true);
ALTER VIEW @serving@.indicator_result_compare_v SET (security_invoker = true);

-- 4. `projects` — the anchor policy. Every other tenant table scopes itself
-- through `id IN (SELECT id FROM projects)`, and policy subqueries run as the
-- querying role, so this one policy is the whole tenancy decision.
ALTER TABLE @global@.projects ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @global@.projects FOR ALL
    USING (
        owner_id = (SELECT NULLIF(current_setting('ghsci.principal', true), ''))
        OR (
            owner_id IS NULL
            AND (SELECT NULLIF(current_setting('ghsci.principal', true), ''))
                IS NOT NULL
        )
    )
    WITH CHECK (
        owner_id = (SELECT NULLIF(current_setting('ghsci.principal', true), ''))
        OR (
            owner_id IS NULL
            AND (SELECT NULLIF(current_setting('ghsci.principal', true), ''))
                IS NOT NULL
        )
    );
-- WITH CHECK mirrors USING exactly: a principal-less connection can write
-- nothing (not even unowned rows — those would be invisible to their own
-- writer), and no principal can stamp another principal's owner_id, so
-- ownership TRANSFER stays a privileged-role operation.

-- 5. `tasks` carries no project_id (it is reached through its run), so it
-- scopes through `runs`, whose own policy scopes through `projects`.
ALTER TABLE @global@.tasks ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant ON @global@.tasks FOR ALL
    USING (run_id IN (SELECT id FROM @global@.runs))
    WITH CHECK (run_id IN (SELECT id FROM @global@.runs));

-- 6. Every table carrying `project_id` — the same inventory
-- `_PROJECT_TABLES_CHILD_FIRST` names in the adapter, and the same contract
-- test that guards that list guards this one: a new project table added
-- without a policy shows up as a cross-tenant leak in the RLS tests.
DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        '@global@.project_config_snapshot',
        '@global@.runs',
        '@global@.project_layers_manifest',
        '@global@.incidents',
        '@catalog@.data_source',
        '@catalog@.ingestion_run',
        '@catalog@.ingestion_quarantine',
        '@catalog@.file_asset',
        '@catalog@.scenario',
        '@catalog@.phase_output_marker',
        '@catalog@.loader_output_manifest',
        '@catalog@.input_generation',
        '@curated@.feature_type',
        '@curated@.feature',
        '@curated@.observation',
        '@curated@.scenario_delta',
        '@curated@.feature_relationship',
        '@curated@.indicator_result_set',
        '@curated@.indicator_result',
        '@curated@.report_run'
    ] LOOP
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant ON %s FOR ALL '
            'USING (project_id IN (SELECT id FROM @global@.projects)) '
            'WITH CHECK (project_id IN (SELECT id FROM @global@.projects))',
            t
        );
    END LOOP;
END $$;

-- The five catalog-sync tables (`indicator_definition`, `indicator_input`,
-- `indicator_dependency`, `indicator_catalog_sync`, `report_definition`)
-- carry no project_id: they are the deployment-wide indicator catalog, shared
-- by design, and stay policy-free.
