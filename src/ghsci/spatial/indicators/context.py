from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

import duckdb

from ghsci.api.models import LayerSourceType
from ghsci.cache.artifacts import save_geodataframe_to_geoparquet
from ghsci.settings.loader import get_projects_root
from ghsci.spatial.indicators.connection_pool import DuckDBConnectionPool

from .constants import (
    CACHE_KEY_HASH_LENGTH,
    DEFAULT_CRS,
    DEFAULT_SCHEMA,
    SHORT_HASH_LENGTH,
)
from .db_query import compile_structured_select
from .exceptions import LayerRegistrationError, QueryCompilationError
from .fingerprints import short_hash
from .layer_handle import LayerHandle

logger = logging.getLogger(__name__)


def _resolve_project_db_path(*, run_context: Mapping[str, Any]) -> Path:
    project_name = str(run_context.get("project_name") or "").strip()
    if not project_name:
        project_name = "NO_PROJECT"
    return Path(get_projects_root()) / project_name / "db" / "project.duckdb"


class DuckDBSession:
    """A single DuckDB connection + per-connection layer registry.

    This is the Option C mechanism: stable relation names keyed by layer fingerprint,
    stored per-session (no global state).
    """

    def __init__(self, conn: duckdb.DuckDBPyConnection):
        self._conn = conn
        self._registered: Dict[str, str] = {}  # fingerprint -> relation_name

    @property
    def raw(self) -> duckdb.DuckDBPyConnection:
        return self._conn

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def execute(self, sql: str, params: Optional[object] = None):
        return self._conn.execute(sql, params)

    def ensure_layer_relation(self, layer: Any) -> str:
        fp = str(layer.fingerprint().value)
        existing = self._registered.get(fp)
        if existing:
            return existing

        rel_name = f"layer_{short_hash(fp, n=SHORT_HASH_LENGTH)}"

        source = getattr(layer, "source", None)
        source_type = getattr(source, "source_type", None)

        # FILE sources: create TEMP VIEW over read_parquet when possible
        try:
            if source_type == LayerSourceType.FILE:
                path = getattr(source, "path", None)
                if path:
                    p = Path(path).resolve()
                    path_str = str(p)
                    # Security: validate resolved path contains only safe characters
                    # Allow alphanumeric, common path chars, and Windows drive letters (C:)
                    allowed_chars = set("/._- :\\")
                    for c in path_str:
                        if not (c.isalnum() or c in allowed_chars):
                            raise ValueError(
                                f"Unsafe path characters in {path_str!r}: {c!r}"
                            )
                    # Additional check: ensure no SQL injection attempts (semicolons, comments)
                    dangerous_patterns = [";", "--", "/*", "*/", "xp_", "sp_"]
                    for pattern in dangerous_patterns:
                        if pattern in path_str:
                            raise ValueError(
                                f"Potentially unsafe path pattern detected: {path_str!r}"
                            )
                    if path_str.lower().endswith(".parquet"):
                        # Use TEMP TABLE with parameterized query instead of VIEW for better security
                        # DuckDB supports parameterized queries for CREATE TABLE ... AS SELECT
                        # This is safer than f-string SQL construction
                        try:
                            # Create temp table using parameterized query
                            self._conn.execute(
                                f"CREATE TEMP TABLE {rel_name} AS SELECT * FROM read_parquet(?)",
                                [path_str],  # Parameterized - prevents SQL injection
                            )
                        except Exception:
                            # Fallback: if parameterized query fails, use escaped string
                            # (some DuckDB versions may not support parameterized read_parquet)
                            escaped = path_str.replace("'", "''")
                            self._conn.execute(
                                f"CREATE OR REPLACE TEMP VIEW {rel_name} AS SELECT * FROM read_parquet('{escaped}')"
                            )
                        self._registered[fp] = rel_name
                        return rel_name
        except Exception:
            # Fall back to registration path below
            pass

        # DATABASE sources: if the session is connected to the correct DB, return a qualified table
        # for the simplest case; otherwise materialize a TEMP TABLE for filtered queries.
        if source_type == LayerSourceType.DATABASE:
            q = dict(getattr(source, "query", None) or {})
            schema = str(q.get("schema") or DEFAULT_SCHEMA)
            table = str(q.get("table") or "").strip()
            if not table:
                raise QueryCompilationError("DATABASE layer requires query.table")

            # If no constraints beyond (schema,table), return the qualified name directly.
            has_constraints = any(
                k in q
                for k in ("filters", "bbox", "columns", "limit", "offset", "order_by")
            )
            qualified = f'"{schema}"."{table}"'
            if not has_constraints:
                self._registered[fp] = qualified
                return qualified

            compiled = compile_structured_select(
                q, default_schema=DEFAULT_SCHEMA, connection=self._conn
            )
            # Materialize into a TEMP TABLE to keep parameterization (views can't be parameterized reliably).
            self._conn.execute(f"DROP TABLE IF EXISTS {rel_name}")
            self._conn.execute(
                f"CREATE TEMP TABLE {rel_name} AS {compiled.sql}",
                compiled.params,
            )
            self._registered[fp] = rel_name
            return rel_name

        # Fallback: register in-memory object (Arrow/DataFrame/GeoDataFrame) once.
        obj = layer.as_object() if hasattr(layer, "as_object") else None
        if obj is None:
            raise LayerRegistrationError(
                "Layer has no loadable object for DuckDB registration"
            )

        try:
            self._conn.register(rel_name, obj)
        except duckdb.InvalidInputException as e:
            raise LayerRegistrationError(
                f"Failed to register layer {layer.name!r} into DuckDB: invalid input format. "
                f"Layer type: {type(obj).__name__}. Error: {e}"
            ) from e
        except duckdb.CatalogException as e:
            raise LayerRegistrationError(
                f"Failed to register layer {layer.name!r} into DuckDB: catalog error. "
                f"Layer type: {type(obj).__name__}. Error: {e}"
            ) from e
        except duckdb.TypeMismatchException as e:
            raise LayerRegistrationError(
                f"Failed to register layer {layer.name!r} into DuckDB: type mismatch. "
                f"Layer type: {type(obj).__name__}. Error: {e}"
            ) from e
        except Exception as e:
            raise LayerRegistrationError(
                f"Failed to register layer {layer.name!r} into DuckDB: {type(e).__name__}: {e}"
            ) from e

        self._registered[fp] = rel_name
        return rel_name


@dataclass
class DuckDBRuntime:
    project: DuckDBSession
    job: DuckDBSession


@dataclass
class TempManager:
    root: Path

    def path(self, name: str) -> Path:
        # Sanitize name to prevent path traversal
        safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in str(name))
        p = (self.root / safe_name).resolve()
        # Security: ensure resolved path is within root (prevent traversal)
        root_resolved = self.root.resolve()
        try:
            p.relative_to(root_resolved)
        except ValueError:
            raise ValueError(f"Path {p} is outside temp root {root_resolved}")
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def cleanup(self) -> None:
        try:
            if self.root.exists():
                shutil.rmtree(self.root)
        except Exception:
            # best-effort; never fail job cleanup
            pass


@dataclass
class CacheManager:
    artifacts_dir: Path
    indicator_id: str

    def _normalize_input_value_for_cache(self, value: Any) -> str:
        """Normalize an input value into a deterministic string for cache keys.

        - For layer-like objects exposing .fingerprint(), use their fingerprint value.
        - For other values, fall back to a stable JSON representation, then str().
        """
        # Prefer explicit layer fingerprints when available
        if hasattr(value, "fingerprint"):
            try:
                fp_obj = value.fingerprint()
                fp_value = getattr(fp_obj, "value", fp_obj)
                return str(fp_value)
            except Exception:
                # If fingerprinting fails for any reason, fall back to generic handling
                pass

        # Generic path: JSON serialization with deterministic options
        try:
            return json.dumps(
                value,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
        except TypeError:
            # Ultimate fallback: string conversion
            return str(value)

    def _intermediate_key(
        self, *, name: str, inputs: Dict[str, Any], params: Dict[str, Any]
    ) -> str:
        # Deterministic key scoped to this indicator + inputs + params
        inputs_fp: Dict[str, str] = {}
        for k, v in (inputs or {}).items():
            inputs_fp[k] = self._normalize_input_value_for_cache(v)
        payload = {
            "indicator_id": self.indicator_id,
            "name": name,
            "inputs": inputs_fp,
            "params": dict(params or {}),
        }
        return short_hash(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str),
            n=CACHE_KEY_HASH_LENGTH,
        )

    def get_or_compute(
        self,
        *,
        name: str,
        inputs: Dict[str, Any],
        params: Optional[Dict[str, Any]] = None,
        compute: Callable[[], Any],
        materialize_as: str = "geoparquet",
    ) -> LayerHandle:
        """Get or compute a reusable intermediate, materialized as an artifact file.

        Storage is under `<artifacts_dir>/intermediate/` and is stable for the indicator cache_key.
        """
        params = dict(params or {})
        key = self._intermediate_key(name=name, inputs=inputs, params=params)
        intermediate_dir = self.artifacts_dir / "intermediate"
        intermediate_dir.mkdir(parents=True, exist_ok=True)
        # Sanitize name to prevent path traversal (defense in depth - indicator code is trusted)
        safe_name = "".join(c if c.isalnum() or c in "_-" else "_" for c in str(name))[
            :64
        ]
        out_path = intermediate_dir / f"{safe_name}__{key}.parquet"

        from ghsci.api.models import DataType, LayerSource, LayerSourceType, LayerSpec

        def _file_handle() -> LayerHandle:
            src = LayerSource(source_type=LayerSourceType.FILE, path=str(out_path))
            # Treat cached intermediates as vector-by-default; authors can materialize their own
            # specialized formats if needed.
            spec = LayerSpec(name=name, data_type=DataType.VECTOR, crs=DEFAULT_CRS)
            import geopandas as gpd  # type: ignore

            return LayerHandle(
                name=name,
                spec=spec,
                source=src,
                _loader=lambda: gpd.read_parquet(out_path),
            )

        if out_path.exists() and out_path.stat().st_size > 0:
            return _file_handle()

        obj = compute()

        # Materialize
        if materialize_as == "geoparquet":
            import geopandas as gpd  # type: ignore

            if not isinstance(obj, gpd.GeoDataFrame):
                raise TypeError(
                    f"cache.get_or_compute(name={name!r}) expected GeoDataFrame for geoparquet, got {type(obj).__name__}"
                )
            save_geodataframe_to_geoparquet(obj, out_path)
        else:
            # fallback: pandas -> parquet
            try:
                obj.to_parquet(out_path, index=False)  # type: ignore[attr-defined]
            except Exception as e:
                raise TypeError(
                    f"Unsupported materialize_as={materialize_as!r} for intermediate {name!r}: {e}"
                ) from e

        # Return as a file-backed handle for downstream DuckDB/GeoPandas usage
        return _file_handle()


@dataclass
class IndicatorContext:
    """Runtime context passed to indicator implementations."""

    job_id: str
    indicator_id: str
    cache_key: str
    run_context: Dict[str, Any]
    artifacts_dir: Path
    work_dir: Path

    duckdb: DuckDBRuntime
    prereqs: Dict[str, Any]
    sample_points: Any = None
    temp: Optional[TempManager] = None
    cache: Optional[CacheManager] = None

    def close(self) -> None:
        # Best-effort resource cleanup
        try:
            self.duckdb.job.close()
        finally:
            try:
                self.duckdb.project.close()
            except Exception:
                pass
        try:
            if self.temp is not None:
                self.temp.cleanup()
        except Exception:
            pass


def build_indicator_context(
    *,
    job_id: str,
    indicator_id: str,
    cache_key: str,
    run_context: Dict[str, Any],
    artifacts_dir: Path,
    work_dir: Path,
    prereqs: Optional[Dict[str, Any]] = None,
    sample_points: Any = None,
) -> IndicatorContext:
    """Factory for IndicatorContext.

    - project session: read-only file-backed project DB connection
    - job session: file-backed DuckDB scoped to this job for temp tables/intermediates

    Raises:
        RuntimeError: If context creation fails (connections are cleaned up automatically).
    """
    project_conn = None
    job_conn = None
    tmp_conn = None
    try:
        pool = DuckDBConnectionPool()

        # Project database: file-backed DuckDB shared across jobs for this project.
        project_db = _resolve_project_db_path(run_context=run_context)
        project_db.parent.mkdir(parents=True, exist_ok=True)
        # Create empty DB file if missing so read_only connections can open it.
        if not project_db.exists():
            # Create and configure a writable connection once, then close.
            tmp_conn = pool.get_connection(str(project_db), read_only=False)
            try:
                tmp_conn.close()
            except Exception:
                pass
            finally:
                tmp_conn = None

        # Read-only project connection via spatial connection pool
        project_conn = pool.get_connection(str(project_db), read_only=True)

        # Job database: file-backed DuckDB scoped to this job for reproducible debugging.
        job_db = Path(work_dir) / "db" / "job.duckdb"
        job_db.parent.mkdir(parents=True, exist_ok=True)
        job_conn = pool.get_connection(str(job_db), read_only=False)

        # Create context - if this fails, connections will be cleaned up in finally
        ctx = IndicatorContext(
            job_id=str(job_id),
            indicator_id=str(indicator_id),
            cache_key=str(cache_key),
            run_context=dict(run_context or {}),
            artifacts_dir=Path(artifacts_dir),
            work_dir=Path(work_dir),
            duckdb=DuckDBRuntime(
                project=DuckDBSession(project_conn), job=DuckDBSession(job_conn)
            ),
            prereqs=dict(prereqs or {}),
            sample_points=sample_points,
            temp=TempManager(root=Path(work_dir)),
            cache=CacheManager(
                artifacts_dir=Path(artifacts_dir), indicator_id=str(indicator_id)
            ),
        )
        # Clear references after successful context creation so they're not closed in finally
        # The context now owns the connections via DuckDBSession
        project_conn = None
        job_conn = None
        return ctx
    except Exception as e:
        # Cleanup on failure - ensure all connections are closed
        # Order matters: close job_conn first, then project_conn, then tmp_conn
        if job_conn is not None:
            try:
                job_conn.close()
            except Exception:
                pass
            job_conn = None
        if project_conn is not None:
            try:
                project_conn.close()
            except Exception:
                pass
            project_conn = None
        if tmp_conn is not None:
            try:
                tmp_conn.close()
            except Exception:
                pass
            tmp_conn = None
        raise RuntimeError(f"Failed to build indicator context: {e}") from e
    finally:
        # Final safety net: ensure cleanup even if exception in except block
        if job_conn is not None:
            try:
                job_conn.close()
            except Exception:
                pass
        if project_conn is not None:
            try:
                project_conn.close()
            except Exception:
                pass
        if tmp_conn is not None:
            try:
                tmp_conn.close()
            except Exception:
                pass
