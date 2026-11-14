"""The ``where`` row filter: its grammar, its evaluator and its refusals.

A filter such as ``kind == 'district' and pop > 1000`` selects the rows of a region
or custom-area file. ``parse_where`` checks it against a safe grammar (comparisons of
columns with literals, combined with and/or/not) before any file is opened;
``compile_where`` turns the parsed filter into a boolean mask over a frame's rows,
without ``DataFrame.eval``. Every refusal is a ``WhereError`` whose ``kind`` picks a
pair of messages from ``WHERE_MESSAGES``: the region's, and the custom-area upload's.

The evaluator reproduces what ``DataFrame.eval`` (pandas' python engine, the only one
installed) did with these filters, so a filter selects the rows it always has:
``&`` / ``|`` are ``and`` / ``or`` with their precedence; ``==`` / ``!=`` with a
string or a list is a membership test; ``in`` a list naming a column compares with
each element; a scalar beside a ``float32`` column is a ``float32``; and one beside a
datetime column is a ``Timestamp``. It refuses what pandas could not evaluate and,
at the node itself, what pandas would have evaluated wrongly: an operand of
and/or/not that is not a true/false condition (pandas takes a number bitwise and a
text by truthiness).
"""

from __future__ import annotations

import ast
import datetime
import io
import math
import operator
import tokenize
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

if TYPE_CHECKING:
    import pandas as pd

# Safe grammar, by AST-node allowlist rather than a leaky string blacklist: no
# calls, attribute access or ``@``-locals (the route to code execution through
# ``DataFrame.query`` / ``eval``, which nothing here calls any more). ``is`` /
# ``is not`` are left out: pandas never evaluated them.
_ALLOWED_WHERE_NODES: tuple[type[ast.AST], ...] = (
    ast.Expression,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.UAdd,
    ast.Invert,
    ast.BinOp,
    ast.BitAnd,
    ast.BitOr,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.List,
    ast.Tuple,
)

WHERE_MAX_DEPTH = 470
"""How deeply a filter may nest, counted as pandas nested it (``and`` / ``or`` of
``n`` parts is ``n - 1`` deep). pandas ran out of recursion at 470 to 490, depending
on the caller; the limit is now fixed at the low end."""

WHERE_EXCERPT_LENGTH = 80

WhereErrorKind = Literal[
    "syntax",
    "construct",
    "unknown_column",
    "not_a_condition",
    "mismatch",
    "too_long",
    "matched_nothing",
]

_UPLOAD_INVALID = (
    "The where filter {q} cannot be used ({reason}). Compare columns with values, "
    "combined with and/or, such as type == 'district', or clear the filter."
)
_REGION_EVALUATED = (
    "{context}: where filter {q} cannot be evaluated on {file} ({reason}). "
)

WHERE_MESSAGES: dict[WhereErrorKind, tuple[str, str]] = {
    "syntax": (
        "{context}: where filter {q} is not a valid column-comparison expression "
        "({reason}). Use comparisons of columns to literals combined with and/or — "
        'e.g. admin_level >= 8 and country == "ES". Column names must be plain '
        "identifiers (no spaces/backticks).",
        _UPLOAD_INVALID,
    ),
    "construct": (
        "{context}: where filter {q} uses a disallowed construct ({construct}). Only "
        "column/literal comparisons combined with and/or/not are allowed — function "
        "calls, attribute access, and @-variables are rejected for safety.",
        _UPLOAD_INVALID,
    ),
    "unknown_column": (
        "{context}: where filter {q} names a column {file} does not have. "
        "It has: {columns}.",
        "The where filter {q} uses a column the file does not have. It has: {columns}.",
    ),
    "not_a_condition": (
        _REGION_EVALUATED + "Write a comparison, such as {example}.",
        "The where filter {q} is not a true/false condition{part}. Compare a column "
        "with a value, such as {example}, or clear the filter.",
    ),
    "mismatch": (
        _REGION_EVALUATED + "Compare each column with a value of its own type.",
        "The where filter {q} compares a column with a value of another type "
        "({reason}). Compare numbers with numbers and text with quoted text, or "
        "clear the filter.",
    ),
    "too_long": (
        _REGION_EVALUATED + "Write a shorter filter.",
        "The where filter {q} is too long to evaluate. Shorten it, for example with "
        "in ['a', 'b'] in place of a chain of or, or clear the filter.",
    ),
    "matched_nothing": (
        "{context}: where filter {q} matched zero rows in {file}. Check the filter "
        "expression — safe column-comparison grammar.",
        "The where filter {q} matches no rows of the file. Check the filter, or "
        "clear it.",
    ),
}
"""Each refusal's message, worded for a region (``str()`` of the error) and for a
custom-area upload (``WhereError.message("upload")``)."""


class WhereError(ValueError):
    """A ``where`` filter refused: ``kind`` says why (``WHERE_MESSAGES``).

    ``reason`` is the detail in parentheses (the parser's message, the refused
    construct, pandas' message for a comparison it cannot make); ``operand`` the part
    of the filter that is not a true/false condition, when not the whole of it;
    ``number_column`` the number column used as a condition, for the hint;
    ``columns`` the file's columns. ``compile_where`` does not know the filter's text
    or file: ``read_vector_features`` sets ``where`` and ``path``."""

    def __init__(
        self,
        kind: WhereErrorKind,
        *,
        where: str = "",
        path: str | None = None,
        context: str = "ROI",
        reason: str | None = None,
        construct: str | None = None,
        operand: str | None = None,
        number_column: str | None = None,
        columns: tuple[str, ...] = (),
    ) -> None:
        super().__init__(kind)
        self.kind = kind
        self.where = where
        self.path = path
        self.context = context
        self.reason = reason
        self.construct = construct
        self.operand = operand
        self.number_column = number_column
        self.columns = columns

    def message(self, audience: Literal["region", "upload"] = "region") -> str:
        """The message for a region file's filter, or a custom-area upload's."""
        example = (
            f"`{self.number_column} == 1` (a true/false column with blanks reads as "
            "numbers)"
            if self.number_column is not None
            else "kind == 'district'"
        )
        reason = self.reason
        if self.kind == "not_a_condition":
            subject = (
                "it"
                if self.operand is None
                else f"`{where_excerpt(self.operand, quoted=False)}`"
            )
            reason = (
                f"{subject} is not a true/false condition (e.g. `kind == 'district'`)"
            )
        elif self.kind == "too_long":
            reason = "it is too long to evaluate"
        part = (
            f" (`{where_excerpt(self.operand, quoted=False)}` is not one)"
            if self.operand is not None
            else ""
        )
        template = WHERE_MESSAGES[self.kind][audience == "upload"]
        return template.format(
            context=self.context,
            q=where_excerpt(self.where),
            file=repr(self.path),
            reason=reason,
            construct=self.construct,
            columns=", ".join(self.columns),
            example=example,
            part=part,
        )

    def __str__(self) -> str:
        return self.message("region")


def where_excerpt(text: str, *, quoted: bool = True) -> str:
    """``text`` as quoted in a message: at most the first 80 characters, then ``…``.
    Not ``quoted``: the same, escaped as quoted, without the quotes (for a message
    that sets it in backticks)."""
    if len(text) > WHERE_EXCERPT_LENGTH:
        text = text[:WHERE_EXCERPT_LENGTH] + "\u2026"
    excerpt = repr(text)
    return excerpt if quoted else excerpt[1:-1]


# ---- parsing ---------------------------------------------------------------


def validate_where_expression(where: str, *, context: str = "ROI") -> None:
    """Raise ``WhereError`` (``syntax`` / ``construct``) unless ``where`` parses as
    Python and uses only the safe grammar: comparisons of columns with literals (or
    other columns), combined with ``and`` / ``or`` / ``not`` (and ``&`` / ``|``),
    and ``in`` lists — e.g. ``admin_level >= 8 and country == "ES"``. ``context``
    names the setting in the message (the report's boundary layers take the same
    filter)."""
    for node in ast.walk(_parse(where, where, context)):
        if not isinstance(node, _ALLOWED_WHERE_NODES):
            construct = type(node).__name__
            raise WhereError(
                "construct",
                where=where,
                context=context,
                construct=construct,
                reason=f"{construct} is not allowed",
            )


def parse_where(where: str, *, context: str = "ROI") -> ast.Expression:
    """``where``, checked (``validate_where_expression``), as the tree to evaluate
    (``compile_where``): ``&`` / ``|`` read as ``and`` / ``or``, with their
    precedence, as pandas read them (``a >= 8 & b == 'ES'`` is ``(a >= 8) and
    (b == 'ES')``, not Python's ``a >= (8 & b) == 'ES'``). A filter over more than
    one line (by ``str.splitlines``, blank lines aside) is refused, as pandas
    refused it; so is ``x in [col]``, ``in`` a list of one column, which pandas lost
    (outside a chain of comparisons, where it is ``x == col``)."""
    validate_where_expression(where, context=context)
    lines = [line.strip() for line in where.splitlines() if line.strip()]
    if len(lines) != 1:
        raise WhereError(
            "syntax", where=where, context=context, reason="it spans more than one line"
        )
    pieces = []
    for token in _where_tokens(lines[0]) or ():  # it parsed, so it tokenizes
        text = token.string
        if token.type == tokenize.COMMENT:
            text = ""
        elif token.type == tokenize.OP and text in ("&", "|"):
            text = "and" if text == "&" else "or"
        pieces.append(text)
    tree = _parse(" ".join(p for p in pieces if p.strip()), where, context)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Compare)
            and len(node.ops) == 1
            and isinstance(node.ops[0], ast.In | ast.NotIn)
            and isinstance(node.comparators[0], ast.List | ast.Tuple)
            and len(node.comparators[0].elts) == 1
            and isinstance(node.comparators[0].elts[0], ast.Name)
        ):
            inside = isinstance(node.ops[0], ast.In)
            raise WhereError(
                "syntax",
                where=where,
                context=context,
                reason=f"to compare with one column, write {'==' if inside else '!='} "
                f"rather than {'in' if inside else 'not in'} [...]",
            )
    return tree


def _parse(text: str, where: str, context: str) -> ast.Expression:
    """``text`` (``where`` or its reading) parsed; ``WhereError`` if it does not."""
    try:
        return ast.parse(text, mode="eval")
    except (SyntaxError, ValueError) as exc:
        reason = exc.msg if isinstance(exc, SyntaxError) else str(exc)
        raise WhereError("syntax", where=where, context=context, reason=reason) from exc
    except (RecursionError, MemoryError) as exc:
        raise WhereError(
            "syntax", where=where, context=context, reason="it is nested too deeply"
        ) from exc


def _where_tokens(where: str) -> list[tokenize.TokenInfo] | None:
    """``where``'s Python tokens, or None when it does not tokenize."""
    try:
        return list(tokenize.generate_tokens(io.StringIO(where.strip()).readline))
    except (tokenize.TokenError, SyntaxError):
        return None


#: GDAL's comparison words, as the region grammar spells them.
_SQL_WORDS = {"AND": "and", "OR": "or", "NOT": "not", "IN": "in"}


def respell_gdal_where(where: str) -> str | None:
    """``where`` read as GDAL's comparison subset (``=``, ``<>``, ``AND``, ``OR``,
    ``NOT``, ``IN``, ``'…'`` strings with ``''`` for a quote) and written in the
    region grammar, or None when it does not tokenize or is not in that subset. It
    only respells: the result is validated like any other filter, so nothing more is
    allowed. Comments are dropped, on purpose: ``#`` is not comment syntax in
    GDAL/OGR SQL, so no valid legacy filter carries one."""
    tokens = _where_tokens(where)
    if tokens is None:
        return None
    pieces: list[str] = []
    literal: str | None = None  # the string just written, which '' continues
    end = (0, 0)
    for token in tokens:
        kind, text = token.type, token.string
        if kind == tokenize.COMMENT:
            text = ""
        elif kind == tokenize.STRING:
            if len(text) < 2 or text[0] != "'" or text[-1] != "'":
                return None  # "…" is an identifier in SQL; prefixes are Python's
            value = text[1:-1]  # SQL has no backslash escapes
            if literal is not None and token.start == end:
                literal += "'" + value
                pieces[-1] = repr(literal)
            else:
                literal = value
                pieces.append(repr(value))
            end = token.end
            continue
        else:
            literal = None
            if kind == tokenize.OP and text == "=":
                text = "=="
            elif kind == tokenize.OP and text == "<>":  # one token before 3.13
                text = "!="
            elif (
                kind == tokenize.OP
                and text == ">"
                and pieces[-1:] == ["<"]
                and token.start == end
            ):
                pieces[-1], text = "!=", ""
            elif kind == tokenize.NAME and text.upper() in _SQL_WORDS:
                text = _SQL_WORDS[text.upper()]
        pieces.append(text)
        end = token.end
    return " ".join(piece for piece in pieces if piece.strip())


# ---- evaluation ------------------------------------------------------------


@dataclass(frozen=True)
class _Part:
    """A part of the filter, evaluated, with what pandas' checks read from it
    (``pandas.core.computation.ops``): ``op`` is None for a term (a column, a
    literal, a list, or a part pandas evaluated on the spot) and the operator of a
    part it left pending; ``rtype`` its return type; ``scalar`` whether it is one."""

    value: Any
    rtype: Any
    scalar: bool
    op: str | None = None


def _term(value: Any) -> _Part:
    import pandas as pd

    try:
        rtype = value.dtype
    except AttributeError:
        rtype = type(value)
    return _Part(value, rtype, bool(pd.api.types.is_scalar(value)))


def _membership(x: Any, y: Any, *, negate: bool = False) -> Any:
    """``x in y`` (``not in``, ``negate``) as pandas evaluates it: ``isin`` either
    way round if it can, else Python's own."""
    import pandas as pd

    try:
        found = x.isin(y)
    except AttributeError:
        found = None
        if pd.api.types.is_list_like(x):
            try:
                found = y.isin(x)
            except AttributeError:
                pass
        if found is None:
            return x not in y if negate else x in y
    return ~found if negate else found


_COMPARISONS: dict[type[ast.cmpop], str] = {
    ast.Gt: ">",
    ast.Lt: "<",
    ast.GtE: ">=",
    ast.LtE: "<=",
    ast.Eq: "==",
    ast.NotEq: "!=",
    ast.In: "in",
    ast.NotIn: "not in",
}
_BINARY = {
    ">": operator.gt,
    "<": operator.lt,
    ">=": operator.ge,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
    "in": _membership,
    "not in": partial(_membership, negate=True),
    "&": operator.and_,
    "|": operator.or_,
}
_UNARY = {
    ast.UAdd: ("+", operator.pos),
    ast.USub: ("-", operator.neg),
    ast.Invert: ("~", operator.invert),
    ast.Not: ("~", operator.invert),
}
_MEMBERSHIP = {"==": "in", "!=": "not in", "in": "in", "not in": "not in"}
_LOGICAL_UNARY = (ast.Not, ast.Invert)


def _is_datetime(part: _Part) -> bool:
    kind = getattr(part.rtype, "type", part.rtype)
    return isinstance(kind, type) and issubclass(
        kind, datetime.datetime | np.datetime64
    )


def _is_bool_type(rtype: Any) -> bool:
    kind = getattr(rtype, "type", rtype)
    return isinstance(kind, type) and issubclass(kind, bool | np.bool_)


def _timestamp(value: Any) -> Any:
    """A scalar compared with a datetime column, as pandas reads it."""
    import pandas as pd

    if isinstance(value, int | float):
        value = str(value)
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    stamp = pd.Timestamp(value)
    return stamp.tz_convert("UTC") if stamp.tz is not None else stamp


class _Evaluator:
    """Evaluates a parsed filter (``parse_where``) on ``frame``'s rows."""

    def __init__(self, frame: pd.DataFrame) -> None:
        self.frame = frame
        index = frame.index.name if frame.index.name is not None else "ilevel_0"
        self.index_names = {"index", index}

    def resolve(self, name: str) -> Any:
        """A name as pandas resolves it: ``inf`` / ``Inf``, a column, the index."""
        if name in ("inf", "Inf"):
            return math.inf
        if name in self.frame.columns:
            return self.frame[name]
        if name in self.index_names:
            return self.frame.index.to_series()
        from ghsci.roi._geometry import attribute_columns

        raise WhereError("unknown_column", columns=attribute_columns(self.frame))

    def require_condition(self, node: ast.expr, *, whole: bool = False) -> None:
        """Refuse ``node`` (the whole filter, or an operand of and/or/not) unless it
        is a true/false condition: a comparison, a logical operation, a boolean
        literal, or a boolean column."""
        import pandas as pd

        if isinstance(node, ast.Compare | ast.BoolOp) or (
            isinstance(node, ast.UnaryOp) and isinstance(node.op, _LOGICAL_UNARY)
        ):
            return
        if isinstance(node, ast.Constant) and isinstance(node.value, bool):
            return
        number_column = None
        if isinstance(node, ast.Name):
            self.resolve(node.id)  # an unknown column is refused as one
            if node.id in self.frame.columns:
                dtype = self.frame[node.id].dtype
                if pd.api.types.is_bool_dtype(dtype):
                    return
                if pd.api.types.is_numeric_dtype(dtype):
                    number_column = node.id
        raise WhereError(
            "not_a_condition",
            operand=None if whole else ast.unparse(node),
            number_column=number_column,
        )

    def evaluate(self, node: ast.expr, depth: int) -> _Part:
        if depth > WHERE_MAX_DEPTH:
            raise WhereError("too_long")
        if isinstance(node, ast.Constant):
            return _term(node.value)
        if isinstance(node, ast.Name):
            return _term(self.resolve(node.id))
        if isinstance(node, ast.List | ast.Tuple):
            return _term([self.evaluate(e, depth + 1).value for e in node.elts])
        if isinstance(node, ast.UnaryOp):  # inline: one frame per level of nesting
            if isinstance(node.op, _LOGICAL_UNARY):
                self.require_condition(node.operand)
            operand = self.evaluate(node.operand, depth + 1)
            symbol, func = _UNARY[type(node.op)]
            boolean = operand.rtype == np.dtype(bool) or operand.op in _BINARY
            rtype = np.dtype(bool) if boolean else np.dtype(int)
            value = self.apply(func, operand.value)
            return _Part(value, rtype, operand.scalar, op=symbol)
        if isinstance(node, ast.BoolOp):
            for value in node.values:
                self.require_condition(value)
            symbol = "&" if isinstance(node.op, ast.And) else "|"
            return self.fold(symbol, node.values, depth)
        if isinstance(node, ast.Compare):
            return self.compare(node, depth)
        # ``&`` / ``|`` were read as and/or; the grammar allows no other operator.
        raise WhereError("construct", construct=type(node).__name__)

    def fold(self, symbol: str, values: list[ast.expr], depth: int) -> _Part:
        """``values`` combined left to right, as pandas nests them: the first is
        ``len(values) - 1`` deep."""
        count = len(values)
        result = self.evaluate(values[0], depth + count - 1)
        for i, value in enumerate(values[1:], start=1):
            result = self.binary(
                symbol, result, self.evaluate(value, depth + count - i)
            )
        return result

    def compare(self, node: ast.Compare, depth: int) -> _Part:
        if len(node.ops) > 1:  # ``a < b < c`` is ``a < b and b < c``
            parts = [node.left, *node.comparators]
            pairs: list[ast.expr] = [
                ast.Compare(left=parts[i], ops=[op], comparators=[parts[i + 1]])
                for i, op in enumerate(node.ops)
            ]
            return self.fold("&", pairs, depth)
        op, right_node = node.ops[0], node.comparators[0]
        if (
            isinstance(op, ast.In | ast.NotIn)
            and isinstance(right_node, ast.List | ast.Tuple)
            and any(isinstance(e, ast.Name) for e in right_node.elts)
        ):
            # A list naming a column: each element compared in turn (pandas GH#65357;
            # a list of one such element outside a chain is refused by parse_where).
            inside = isinstance(op, ast.In)
            each: list[ast.expr] = [
                ast.Compare(
                    left=node.left,
                    ops=[ast.Eq() if inside else ast.NotEq()],
                    comparators=[e],
                )
                for e in right_node.elts
            ]
            return self.fold("|" if inside else "&", each, depth)
        left = self.evaluate(node.left, depth + 1)
        right = self.evaluate(right_node, depth + 1)
        symbol = _COMPARISONS[type(op)]
        if left.op is None and right.op is None and symbol in _MEMBERSHIP:
            # ``==`` with a string or a list is membership; a string is a list of one.
            if any(isinstance(p.value, list | str) for p in (left, right)):
                symbol = _MEMBERSHIP[symbol]
            if isinstance(right.value, str):
                right = _term([right.value])
            if isinstance(left.value, str):
                left = _term([left.value])
        left, right = self.float32_scalar(left, right), self.float32_scalar(right, left)
        return self.binary(symbol, left, right)

    def float32_scalar(self, part: _Part, other: _Part) -> _Part:
        """``part``, a scalar beside a ``float32`` column, as a ``float32``."""
        if part.scalar and part.op is None and not other.scalar:
            if other.rtype == np.dtype(np.float32):
                return _term(self.apply(np.float32, part.value))
        return part

    def binary(self, symbol: str, left: _Part, right: _Part) -> _Part:
        import pandas as pd

        if (
            symbol in ("&", "|")
            and (left.scalar or right.scalar)
            and not (_is_bool_type(left.rtype) and _is_bool_type(right.rtype))
        ):
            raise WhereError("not_a_condition")  # pandas cannot combine them
        if left.op is None and right.op is None:
            if _is_datetime(left) and right.scalar:
                right = _term(self.apply(_timestamp, right.value))
            if _is_datetime(right) and left.scalar:
                left = _term(self.apply(_timestamp, left.value))
        value = self.apply(_BINARY[symbol], left.value, right.value)
        on_the_spot = (
            (symbol not in ("&", "|") and _is_datetime(left))
            or _is_datetime(right)
            or symbol in ("in", "not in")
            or any(
                # ``==``, not ``is``: an object dtype equals ``object``
                rtype == object  # noqa: E721
                or pd.api.types.is_string_dtype(rtype)
                for rtype in (left.rtype, right.rtype)
            )
        )
        if on_the_spot:  # pandas evaluated it there: a term from now on
            return _term(value)
        return _Part(value, np.bool_, left.scalar and right.scalar, op=symbol)

    @staticmethod
    def apply(func: Any, *args: Any) -> Any:
        try:
            return func(*args)
        except RecursionError:
            raise
        except Exception as exc:
            raise WhereError("mismatch", reason=str(exc)) from exc


def compile_where(tree: ast.Expression, frame: pd.DataFrame) -> pd.Series:
    """The boolean mask of the rows of ``frame`` that ``tree`` (``parse_where``)
    selects; a missing value is not a match. A ``WhereError`` refuses it at the part
    that fails: a column ``frame`` does not have (``unknown_column``), a part that
    should be a true/false condition and is not (``not_a_condition``), a comparison
    pandas cannot make (``mismatch``), or nesting deeper than ``WHERE_MAX_DEPTH``
    (``too_long``)."""
    import pandas as pd

    evaluator = _Evaluator(frame)
    try:
        evaluator.require_condition(tree.body, whole=True)
        mask = evaluator.evaluate(tree.body, 0).value
    except RecursionError as exc:
        raise WhereError("too_long") from exc
    if not (
        isinstance(mask, pd.Series)
        and pd.api.types.is_bool_dtype(mask.dtype)
        and len(mask) == len(frame)
    ):
        raise WhereError("not_a_condition")
    return mask.fillna(False).astype(bool)


__all__ = [
    "WHERE_MAX_DEPTH",
    "WHERE_MESSAGES",
    "WhereError",
    "WhereErrorKind",
    "compile_where",
    "parse_where",
    "respell_gdal_where",
    "validate_where_expression",
    "where_excerpt",
]
