from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .constants import DEFAULT_CRS, DEFAULT_GEOMETRY_COLUMN, DEFAULT_SCHEMA
from .exceptions import QueryCompilationError
from .utils.validation import validate_bbox, validate_identifier

logger = logging.getLogger(__name__)


def _qident(name: str) -> str:
    """Quote a SQL identifier if it's valid.

    Uses validate_identifier from utils.validation to ensure consistency.
    """
    validate_identifier(name, "identifier")
    return f'"{name}"'


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    params: List[Any]
    geometry_column: Optional[str] = None


def compile_structured_select(
    query: Dict[str, Any],
    *,
    default_schema: str = DEFAULT_SCHEMA,
    connection: Optional[Any] = None,
) -> CompiledQuery:
    """Compile a structured DATABASE LayerSource.query into parameterized SQL.

    Supported keys (all optional except table):
    - schema: str
    - table: str
    - columns: list[str]
    - geometry_column: str (default: "geometry")
    - filters: dict[str, Any] (value can be scalar, list, bool)
    - bbox: [minx, miny, maxx, maxy] (assumed in bbox_crs)
    - bbox_crs: str (default: DEFAULT_CRS)
    - limit: int
    - offset: int
    - order_by: str
    - direction: "ASC"|"DESC"

    Notes:
    - This intentionally does NOT accept raw SQL in the request.
    """

    q = dict(query or {})

    # Validate input parameters before compilation
    schema = str(q.get("schema") or default_schema)
    table = str(q.get("table") or "").strip()

    if not table:
        raise QueryCompilationError("DATABASE query requires 'table'")

    # Validate identifiers
    validate_identifier(schema, "schema")
    validate_identifier(table, "table")

    geometry_column = str(q.get("geometry_column") or DEFAULT_GEOMETRY_COLUMN)
    validate_identifier(geometry_column, "geometry_column")

    cols = q.get("columns")
    if cols is not None and not isinstance(cols, list):
        raise QueryCompilationError("DATABASE query 'columns' must be a list")

    # Validate column identifiers if provided
    if cols:
        for col in cols:
            validate_identifier(str(col), "column")

    select_cols: List[str] = []
    if cols:
        for c in cols:
            c = str(c)
            if c == geometry_column:
                # Normalize geometry to WKB for client-side conversion
                select_cols.append(f"ST_AsWKB({_qident(c)}) AS {_qident(c)}")
            else:
                select_cols.append(_qident(c))
        select_sql = ", ".join(select_cols)
    else:
        # Select all columns; for geometry, export a WKB column alongside
        select_sql = "*"

    from_sql = f"FROM {_qident(schema)}.{_qident(table)}"

    where_parts: List[str] = []
    params: List[Any] = []

    filters = q.get("filters") or {}
    if filters is not None and not isinstance(filters, dict):
        raise QueryCompilationError("DATABASE query 'filters' must be a dict")

    # Validate filter column identifiers
    for filter_col in filters.keys():
        validate_identifier(str(filter_col), "filter column")

    for k, v in filters.items():
        col = _qident(str(k))
        if isinstance(v, list):
            if not v:
                where_parts.append("1=0")
                continue
            ph = ",".join(["?"] * len(v))
            where_parts.append(f"{col} IN ({ph})")
            params.extend(v)
        elif isinstance(v, bool):
            if v:
                where_parts.append(f"{col} IS NOT NULL AND {col} <> ''")
            else:
                where_parts.append(f"{col} IS NULL OR {col} = ''")
        else:
            where_parts.append(f"{col} = ?")
            params.append(v)

    bbox = q.get("bbox")
    if bbox is not None:
        # Validate bbox using utility function
        validate_bbox(bbox, "bbox")
        bbox_crs = str(q.get("bbox_crs") or DEFAULT_CRS)

        # Validate CRS if connection is available and bbox is provided
        if connection is not None:
            try:
                from ..utils.crs_validation import (
                    get_crs_info,
                    get_table_crs_from_schema,
                )

                stored_crs = get_table_crs_from_schema(connection, schema, table)
                if stored_crs:
                    # Compare CRS using get_crs_info for proper normalization
                    stored_crs_info = get_crs_info(stored_crs)
                    bbox_crs_info = get_crs_info(bbox_crs)

                    # Check if both CRS are valid before comparing
                    if stored_crs_info.get("valid") and bbox_crs_info.get("valid"):
                        # First try comparing EPSG codes (most reliable)
                        stored_epsg = stored_crs_info.get("epsg_code")
                        bbox_epsg = bbox_crs_info.get("epsg_code")

                        if stored_epsg is not None and bbox_epsg is not None:
                            if stored_epsg != bbox_epsg:
                                logger.warning(
                                    f"CRS mismatch detected for {schema}.{table}: "
                                    f"stored geometry CRS is EPSG:{stored_epsg} ({stored_crs_info.get('crs_string', stored_crs)}), "
                                    f"but bbox_crs is EPSG:{bbox_epsg} ({bbox_crs_info.get('crs_string', bbox_crs)}). "
                                    f"Spatial query may be incorrect. Consider transforming the bbox "
                                    f"to match the stored geometry CRS, or transform geometries in indicator code."
                                )
                        else:
                            # Fallback to string comparison if EPSG codes not available
                            stored_crs_normalized = stored_crs_info.get(
                                "crs_string", stored_crs
                            )
                            bbox_crs_normalized = bbox_crs_info.get(
                                "crs_string", bbox_crs
                            )

                            if stored_crs_normalized != bbox_crs_normalized:
                                logger.warning(
                                    f"CRS mismatch detected for {schema}.{table}: "
                                    f"stored geometry CRS is {stored_crs_normalized}, "
                                    f"but bbox_crs is {bbox_crs_normalized}. "
                                    f"Spatial query may be incorrect. Consider transforming the bbox "
                                    f"to match the stored geometry CRS, or transform geometries in indicator code."
                                )
                    elif not stored_crs_info.get("valid"):
                        logger.debug(
                            f"Stored CRS '{stored_crs}' for {schema}.{table} is invalid, skipping CRS validation"
                        )
                    elif not bbox_crs_info.get("valid"):
                        logger.debug(
                            f"Bbox CRS '{bbox_crs}' is invalid, skipping CRS validation"
                        )
            except Exception as e:
                # Don't fail the query compilation if CRS validation fails
                logger.debug(f"Could not validate CRS for {schema}.{table}: {e}")

        # Note: When connection is provided, CRS validation is performed above to detect mismatches.
        # The stored geometry is assumed to be in bbox_crs (most commonly DEFAULT_CRS).
        # If you need transform-on-query, do it in indicator code (trusted) rather than request DSL.
        where_parts.append(
            f"ST_Intersects({_qident(geometry_column)}, ST_MakeEnvelope(?, ?, ?, ?, ?))"
        )
        params.extend([bbox[0], bbox[1], bbox[2], bbox[3], bbox_crs])

    where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

    order_by = q.get("order_by")
    order_sql = ""
    if order_by:
        validate_identifier(str(order_by), "order_by")
        direction = str(q.get("direction") or "ASC").upper()
        if direction not in ("ASC", "DESC"):
            direction = "ASC"
        order_sql = f"ORDER BY {_qident(str(order_by))} {direction}"

    limit_sql = ""
    if q.get("limit") is not None:
        limit_val = q.get("limit")
        if not isinstance(limit_val, int) or limit_val < 0:
            raise QueryCompilationError(
                f"limit must be a non-negative integer, got {limit_val} (type: {type(limit_val).__name__})"
            )
        if limit_val > 0:
            limit_sql = "LIMIT ?"
            params.append(limit_val)

    offset_sql = ""
    if q.get("offset") is not None:
        offset_val = q.get("offset")
        if not isinstance(offset_val, int) or offset_val < 0:
            raise QueryCompilationError(
                f"offset must be a non-negative integer, got {offset_val} (type: {type(offset_val).__name__})"
            )
        offset_sql = "OFFSET ?"
        params.append(offset_val)

    sql = f"SELECT {select_sql} {from_sql} {where_sql} {order_sql} {limit_sql} {offset_sql}".strip()
    return CompiledQuery(sql=sql, params=params, geometry_column=geometry_column)
