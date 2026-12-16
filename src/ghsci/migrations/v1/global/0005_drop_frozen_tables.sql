-- migration-lint: destructive drop-table -- the control plane owns projects since ADR 0026; no code reads or writes these frozen tables
-- Drop the project tables ADR 0026 left frozen in the global store. Only
-- `project_layers_manifest` stays. Children first: `runs` references
-- `project_config_snapshot`.
--
-- FROZEN FROM MERGE, like every applied migration.

DROP TABLE incidents;
DROP TABLE tasks;
DROP TABLE runs;
DROP TABLE project_config_snapshot;
DROP TABLE projects;
