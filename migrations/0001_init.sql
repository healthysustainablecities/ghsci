-- 0001_init.sql
-- (Optional) Create a simple migrations tracking table
BEGIN TRANSACTION;
CREATE TABLE IF NOT EXISTS schema_migrations (
  version VARCHAR PRIMARY KEY,
  applied_at TIMESTAMP DEFAULT now()
);
COMMIT;