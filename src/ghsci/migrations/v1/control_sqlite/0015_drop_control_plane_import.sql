-- migration-lint: destructive drop-table -- the one-time project import is deleted (no compatibility path); nothing reads its marker
-- Drop the one-time import's marker table (0014, ADR 0026). The import itself
-- is deleted: no release reads or writes this table any more.
--
-- FROZEN FROM MERGE, like every applied migration.

DROP TABLE control_plane_import;
