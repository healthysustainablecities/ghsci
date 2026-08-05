"""Render a list of row dicts as a Markdown table.

Shared by ``render_benchmark_summary.py`` and ``render_sweep_summary.py``. Only
the table itself is shared: each renderer keeps its own column spec, sort order
and header prose, because those are genuinely different — one is sorted by mean
runtime over indicator slugs, the other by case over regions and variants.

Missing keys render as an empty cell rather than raising. Both callers build
rows with ``.get()``-defaults already, and a summary that refuses to render
because one field is absent is worse than one with a gap in it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple


class Column(NamedTuple):
    """One table column: display heading, row-dict key, and alignment."""

    heading: str
    key: str
    numeric: bool = False
    """Right-align. Markdown encodes alignment in the separator row, so this has
    to be known up front rather than inferred per cell."""


def markdown_table(rows: Sequence[dict[str, Any]], columns: Sequence[Column]) -> str:
    """A GitHub-flavoured Markdown table. Always ends with a newline.

    Rows are rendered in the order given — sorting is the caller's business.
    """
    if not columns:
        raise ValueError("markdown_table needs at least one column")

    header = "| " + " | ".join(c.heading for c in columns) + " |"
    rule = "| " + " | ".join("---:" if c.numeric else "---" for c in columns) + " |"
    body = [
        "| " + " | ".join(_cell(row.get(c.key)) for c in columns) + " |" for row in rows
    ]
    return "\n".join([header, rule, *body]) + "\n"


def _cell(value: Any) -> str:
    """Stringify one cell. ``None`` becomes empty rather than the literal
    ``"None"``, and pipes are escaped so a value cannot break the table."""
    if value is None:
        return ""
    return str(value).replace("|", "\\|")


__all__ = ["Column", "markdown_table"]
