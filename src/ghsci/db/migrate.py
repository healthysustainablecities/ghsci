# scripts/migrate.py
import duckdb

from ghsci.settings import settings

conn = duckdb.connect(settings.project_root/settings.db_dir/settings.db_url)

print(settings.db_url)
for sql_file in sorted((settings.project_root/settings.migrations_dir).iterdir()):
    print(f"-- Applying {sql_file.name} --")
    with open(sql_file, 'r') as f:
        conn.execute(f.read())
print("Migrations complete.")