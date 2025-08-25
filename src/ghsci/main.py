from ghsci.settings import settings
from ghsci.utils.migration import run_migrations


def main():
    # Ensure required directories exist at startup
    settings.user.ensure_directories()
    # Run migrations for both main and jobs DBs
    run_migrations(settings.core.db_url, settings.core.migrations_dir)
    run_migrations(settings.core.db_jobs_url, settings.core.migrations_dir)

if __name__ == "__main__":
    main()



