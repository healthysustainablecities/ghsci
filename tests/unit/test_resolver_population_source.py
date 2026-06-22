"""Static-validation contract for the population source — locks the bundled
example's apply-readiness (it auto-fetches population, no upload)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.orchestration import validate_static_apply_config
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.testing.factories import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend


@pytest.mark.unit
def test_population_auto_fetch_is_apply_ready_without_upload() -> None:
    """The bundled Las Palmas example uses an auto-fetch population preset (GHSL)
    with NO uploaded raster. Static validation must ACCEPT a population source
    whose params carry ``fetch`` (no ``source_path``) — otherwise "Open example"
    could never apply. (Regression guard for the example being apply-ready.)"""
    cfg = make_project_config(
        population=make_population_source(
            preset="ghsl_ghs_pop_r2023a",
            params={"fetch": {"provider": "ghsl"}},
        )
    )
    # Must not raise (GHSL needs no country, no upload).
    validate_static_apply_config(cfg)


@pytest.mark.unit
def test_population_without_source_or_fetch_is_rejected() -> None:
    """A population source with neither an uploaded ``source_path`` nor an
    auto-fetch ``fetch`` spec is unbuildable; fail loud at config time."""
    cfg = make_project_config(
        population=make_population_source(preset="ghs_pop_2023a", params={}),
    )
    with pytest.raises(UnresolvableConfigError, match="No population raster"):
        validate_static_apply_config(cfg)


@pytest.mark.unit
def test_auto_fetch_without_cache_dir_fails_loud(tmp_path: Path) -> None:
    """An auto-fetch population source resolved WITHOUT ``population_cache_dir``
    must fail loud at resolve time with a clear wiring-error message — not skip
    the ``fetch_cache_dir`` injection and surface a confusing "none provided"
    deep inside the loader at apply time. (Regression guard: the real callers —
    the API route + apply worker — always pass it via cache.dir_for; a missing
    value is an internal bug.)"""
    from uuid import uuid4

    from ghsci.orchestration import resolve_apply_args
    from ghsci.storage.ids import ProjectId

    cfg = make_project_config(
        population=make_population_source(
            preset="ghsl_ghs_pop_r2023a",
            params={"fetch": {"provider": "ghsl"}},
        )
    )
    with duckdb_backend(tmp_path) as _db:
        pb = _db.open_project_backend(ProjectId(uuid4()))
        with pytest.raises(UnresolvableConfigError, match="population_cache_dir"):
            resolve_apply_args(cfg, pb)  # no population_cache_dir → must raise
