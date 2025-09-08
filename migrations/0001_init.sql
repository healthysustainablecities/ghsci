-- 0001_init.sql
-- Create the schema_migrations table
CREATE TABLE IF NOT EXISTS schema_migrations (
  version VARCHAR PRIMARY KEY,
  applied_at TIMESTAMP DEFAULT now()
);
