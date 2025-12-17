"""CQL2-Text parser for DuckDB SQL generation.

Basic implementation of CQL2-Text to SQL WHERE clause conversion.
Adapted from fast-geoparquet-features patterns.
"""

import re
from typing import List, Optional, Tuple


class CQL2Parser:
    """Basic CQL2-Text parser for common filtering operations."""

    # Supported operators mapping to SQL
    OPERATORS = {
        "=": "=",
        "!=": "!=",
        "<": "<",
        "<=": "<=",
        ">": ">",
        ">=": ">=",
        "LIKE": "LIKE",
        "ILIKE": "ILIKE",
    }

    def parse(self, cql_text: str) -> str:
        """Parse CQL2-Text expression into DuckDB SQL WHERE clause.

        Args:
            cql_text: CQL2-Text expression (e.g., "height > 350", "name = 'test'")

        Returns:
            SQL WHERE clause fragment (without WHERE keyword)

        Raises:
            ValueError: If CQL2 expression cannot be parsed
        """
        if not cql_text or not cql_text.strip():
            return ""

        cql_text = cql_text.strip()

        # Handle logical operators (AND/OR)
        if " AND " in cql_text.upper():
            parts = self._split_logical(cql_text, "AND")
            conditions = [self.parse(part.strip()) for part in parts]
            return " AND ".join(f"({cond})" for cond in conditions if cond)

        if " OR " in cql_text.upper():
            parts = self._split_logical(cql_text, "OR")
            conditions = [self.parse(part.strip()) for part in parts]
            return " OR ".join(f"({cond})" for cond in conditions if cond)

        # Handle NOT
        if cql_text.upper().startswith("NOT "):
            inner = self.parse(cql_text[4:].strip())
            return f"NOT ({inner})" if inner else ""

        # Handle parentheses
        if cql_text.startswith("(") and cql_text.endswith(")"):
            inner = self.parse(cql_text[1:-1].strip())
            return f"({inner})" if inner else ""

        # Parse basic comparison
        return self._parse_comparison(cql_text)

    def _split_logical(self, text: str, operator: str) -> List[str]:
        """Split expression on logical operator, respecting parentheses."""
        parts = []
        current = ""
        paren_depth = 0
        i = 0

        while i < len(text):
            char = text[i]

            if char == "(":
                paren_depth += 1
                current += char
            elif char == ")":
                paren_depth -= 1
                current += char
            elif paren_depth == 0:
                # Check for operator (case-insensitive)
                op_upper = operator.upper()
                remaining = text[i : i + len(op_upper) + 2]  # +2 for spaces

                if remaining.upper() == f" {op_upper} ":
                    if current.strip():
                        parts.append(current.strip())
                    current = ""
                    i += len(op_upper) + 1  # Skip operator and space
                    continue
                else:
                    current += char
            else:
                current += char

            i += 1

        if current.strip():
            parts.append(current.strip())

        return parts

    def _parse_comparison(self, expr: str) -> str:
        """Parse basic comparison expression (attr op value)."""
        # Try different operators in order of specificity (longest first)
        for op in ["ILIKE", "LIKE", ">=", "<=", "!=", "=", ">", "<"]:
            if f" {op} " in expr:
                attr, value = expr.split(f" {op} ", 1)
                attr = attr.strip()
                value = value.strip()
                sql_op = self.OPERATORS[op]

                # Validate attribute name (basic SQL injection prevention)
                if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", attr):
                    raise ValueError(f"Invalid attribute name: {attr}")

                # Parse value
                sql_value = self._parse_value(value)
                return f"{attr} {sql_op} {sql_value}"

        raise ValueError(f"Cannot parse comparison expression: {expr}")

    def _parse_value(self, value: str) -> str:
        """Parse value into SQL literal."""
        value = value.strip()

        # String literals
        if (value.startswith("'") and value.endswith("'")) or (
            value.startswith('"') and value.endswith('"')
        ):
            return value

        # Numeric literals
        try:
            # Try integer
            int(value)
            return value
        except ValueError:
            try:
                # Try float
                float(value)
                return value
            except ValueError:
                pass

        # Boolean literals
        if value.upper() in ("TRUE", "FALSE"):
            return value.upper()

        # Default to string literal
        return f"'{value}'"


# Global parser instance
cql2_parser = CQL2Parser()


def parse_cql2_filter(cql_text: Optional[str]) -> str:
    """Parse CQL2-Text filter into SQL WHERE clause.

    Args:
        cql_text: CQL2-Text expression or None

    Returns:
        SQL WHERE clause fragment (empty string if no filter)
    """
    if not cql_text:
        return ""

    try:
        return cql2_parser.parse(cql_text)
    except Exception as e:
        raise ValueError(f"Invalid CQL2 expression: {cql_text}") from e
