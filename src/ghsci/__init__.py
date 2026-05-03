"""GHSCI — Global Healthy and Sustainable Cities Indicators (v2 rebuild).

Public submodules ship progressively per
``docs/architecture/20_MIGRATION_STRATEGY.md``:

- ``ghsci.catalog`` — Layer A2 read-only registries (M1).
- ``ghsci.testing`` — test factories + assertion helpers (M0).
- ``ghsci.storage`` — repository ports + adapters (M0 stubs; M2 shapes; M4 DuckDB).
- ``ghsci.settings`` — typed ``ProjectConfig`` + ``DeploymentConfig`` (M1).
- ``ghsci.loaders`` — typed ``@source_loader`` modules (M5+).
- ``ghsci.indicators`` — typed ``@indicator`` modules (M5+).
- ``ghsci.orchestration`` — orchestrator + run/task DAG (M6).
- ``ghsci.api`` — FastAPI surface (M1+).
- ``ghsci.reports`` — typed ``@report`` modules + renderers (M12).
"""
