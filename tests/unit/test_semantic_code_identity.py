"""The code identity hashes what a module computes, not how its file is laid out.

Every cached result is keyed on the code that produced it. Hashing source bytes
made an edit to a docstring or a comment in any of the ~240 hashed modules move
every loader's and every indicator's key, so every project prepared its data
and computed its indicators again after the deploy, to the same values. The
identity is now each module's syntax tree with its docstrings removed: layout
and comments are not in the tree, and a docstring is the first statement of a
module, class or function body when that statement is a string.

The canonical form is defined in ``_code_identity`` rather than borrowed from
``ast.dump``, whose output differs between Python versions (3.13 leaves empty
fields out), and is pinned below. The pin was checked on CPython 3.12 and 3.13.
"""

from __future__ import annotations

import ast
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ghsci import _code_identity
from ghsci.indicators import _input_fingerprint
from ghsci.loaders import _ingestion

pytestmark = pytest.mark.unit

_SRC = Path(_code_identity.__file__).resolve().parent.parent

_MODULE = '''"""What the module is for."""

import math


class Area:
    """A docstring on a class."""

    factor = 2.0

    def scaled(self, value: float) -> float:
        """A docstring on a method."""
        return value * self.factor


async def mean(values):
    """A docstring on a coroutine."""
    return math.fsum(values) / len(values)
'''

_REWORDED = '''"""Reworded, and longer:
it now spans
three lines."""

# A comment that was not there.
import math


class Area:
    # Comments are not in the tree.
    """Another docstring on the class."""

    factor = 2.0   # nor is this one

    def scaled(self, value: float) -> float:
        """Reworded.

        With a second paragraph."""
        return value * self.factor  # trailing comment

async def mean(values):
    """."""

    return math.fsum(values) / len(values)
'''


def test_docstrings_comments_and_layout_leave_the_digest_alone() -> None:
    assert _code_identity.canonical_source(_REWORDED) == (
        _code_identity.canonical_source(_MODULE)
    )
    assert _code_identity.source_digest(_REWORDED.encode()) == (
        _code_identity.source_digest(_MODULE.encode())
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # A value the module computes with.
        ("factor = 2.0", "factor = 2.5"),
        # An operator.
        ("value * self.factor", "value / self.factor"),
        # A name another module may import.
        ("def scaled(", "def rescaled("),
        # A statement added after the docstring.
        ('"""A docstring on a coroutine."""', '"""Doc."""\n    values = list(values)'),
        # A string that is not the first statement is not a docstring: an
        # attribute docstring becomes a pydantic field description.
        ("factor = 2.0", 'factor = 2.0\n    """The scale."""'),
        # A docstring turned into code is code.
        ('"""A docstring on a method."""', "pass"),
    ],
)
def test_a_code_edit_moves_the_digest(old: str, new: str) -> None:
    edited = _MODULE.replace(old, new, 1)
    assert edited != _MODULE
    assert _code_identity.source_digest(edited.encode()) != (
        _code_identity.source_digest(_MODULE.encode())
    )


def test_the_canonical_form_is_pinned() -> None:
    """The form is part of every cache key, so a change to it, or a Python
    release that parses this source into a different tree, recomputes every
    project. That must be a decision, so this fails first. Fields are sorted by
    name and a field that is ``None`` or empty is left out, which is what keeps
    the form the same when a Python release adds an optional field."""
    assert _code_identity.canonical_source('"""Doc."""\nx = f(1, k=None)\n') == (
        "Module(body=[Assign(targets=[Name(ctx=Store(),id=str:'x')],"
        "value=Call(args=[Constant(value=int:1)],func=Name(ctx=Load(),id=str:'f'),"
        "keywords=[keyword(arg=str:'k',value=Constant(value=NoneType:None))]))])"
    )
    assert _code_identity.source_digest(_MODULE.encode()) == (
        "21466a10cbe55aac8a3ef56080a8c4e71f88c72a3939d59173917f365f852237"
    )


def test_a_file_that_does_not_parse_hashes_its_bytes() -> None:
    broken = b"def f(:\n"
    with pytest.raises(SyntaxError):
        ast.parse(broken)
    assert _code_identity.source_digest(broken) == (
        "bytes:" + hashlib.sha256(broken).hexdigest()
    )
    assert _code_identity.source_digest(broken) != _code_identity.source_digest(
        b"def f():\n    pass\n"
    )


def _reword_docstrings(source: bytes) -> bytes:
    """``source`` with every docstring replaced by one of a different length and
    a comment line added above it, so every later line moves."""
    text = source.decode()
    lines = text.splitlines(keepends=True)
    tree = ast.parse(text)
    docstrings = [
        node.body[0]
        for node in ast.walk(tree)
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    ]
    assert docstrings, "the module under test has no docstring to reword"
    # Bottom up, so earlier positions stay valid.
    for node in sorted(docstrings, key=lambda n: n.lineno, reverse=True):
        start, end = node.lineno - 1, (node.end_lineno or node.lineno) - 1
        indent = lines[start][: node.col_offset]
        lines[start : end + 1] = [
            f"{indent}# reworded\n",
            f'{indent}"""Reworded."""\n',
        ]
    return "".join(lines).encode()


# One module in each hashed closure: storage code is in both, the worker is the
# indicators' shared level and the family module their per-module level.
_EDITED = (
    "ghsci/storage/duckdb/feature.py",
    "ghsci/indicators/worker.py",
    "ghsci/indicators/builtins/city_profile.py",
)


def _identities() -> dict[str, str]:
    import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
    from ghsci.indicators import indicator_registry

    _ingestion.loader_code_version.cache_clear()
    _input_fingerprint._shared_core_hash.cache_clear()  # noqa: SLF001
    _input_fingerprint._module_source_hash.cache_clear()  # noqa: SLF001
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import RegionLoader

    identities = {
        f"loader:{cls.__name__}": _ingestion.loader_code_version(cls)
        for cls in (RegionLoader, RasterGridLoader)
    }
    for spec in indicator_registry.all_specs():
        identities[spec.slug] = _input_fingerprint.indicator_code_version(spec)
    assert len(identities) > 1, "no indicator is registered"
    return identities


@pytest.fixture
def clear_identity_caches() -> object:
    yield
    _ingestion.loader_code_version.cache_clear()
    _input_fingerprint._shared_core_hash.cache_clear()  # noqa: SLF001
    _input_fingerprint._module_source_hash.cache_clear()  # noqa: SLF001


def _serve_edited(
    monkeypatch: pytest.MonkeyPatch, edit: object, files: tuple[str, ...]
) -> None:
    targets = {(_SRC / name).resolve() for name in files}
    assert all(path.is_file() for path in targets)
    read_bytes = Path.read_bytes

    def edited_read(self: Path) -> bytes:
        data = read_bytes(self)
        return edit(data) if self.resolve() in targets else data  # type: ignore[operator]

    monkeypatch.setattr(Path, "read_bytes", edited_read)


@pytest.mark.usefixtures("clear_identity_caches")
def test_a_docstring_only_edit_keeps_every_code_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The done-when claim on the real closures: the loaders' identity and every
    registered indicator's are the same after rewording every docstring of a
    storage module, the indicator worker and a family module.

    Nor does an edit to ``methodology.py``, the table of every version's rules,
    move one: its rules reach an indicator's key as the SHA-256 of the policy it
    runs under (``methodology_policy``), as data."""
    before = _identities()
    _serve_edited(monkeypatch, _reword_docstrings, _EDITED)
    _serve_edited(
        monkeypatch,
        lambda data: data + b"\n_PROBE = 1\n",
        ("ghsci/indicators/methodology.py",),
    )
    assert _identities() == before


@pytest.mark.usefixtures("clear_identity_caches")
def test_a_code_edit_moves_the_identities_that_hash_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _identities()
    _serve_edited(
        monkeypatch,
        lambda data: data + b"\n_PROBE = 1\n",
        ("ghsci/indicators/builtins/city_profile.py",),
    )
    after = _identities()
    # The family module is the per-module level of its own slugs only.
    assert after["population_per_sqkm"] != before["population_per_sqkm"]
    loaders = {name for name in before if name.startswith("loader:")}
    assert loaders and all(after[name] == before[name] for name in loaders)
    moved = {slug for slug in before if after[slug] != before[slug]}
    assert moved and not moved & loaders
    assert moved < set(before)


def test_a_file_is_parsed_for_its_imports_once() -> None:
    _code_identity._imports.cache_clear()
    root = Path(_code_identity.__file__)
    first = _code_identity.import_closure([root])
    misses = _code_identity._imports.cache_info().misses
    assert _code_identity.import_closure([root]) == first
    assert _code_identity._imports.cache_info().misses == misses


def test_an_edited_file_is_read_again() -> None:
    package = ("ghsci", "loaders")
    assert _code_identity._imports(b"from . import runner", package) == (
        ("ghsci.loaders", ("ghsci.loaders.runner",)),
    )
    assert _code_identity._imports(b"import ghsci.api, os", package) == (
        (None, ("ghsci.api", "os")),
    )


def test_concurrent_callers_share_one_computation() -> None:
    calls = []

    @_code_identity.cache_once
    def slow(key: str) -> str:
        calls.append(key)
        time.sleep(0.05)
        return key

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(slow, ["a"] * 4)) == ["a"] * 4
    assert calls == ["a"]
    slow.cache_clear()
    slow("a")
    assert calls == ["a", "a"]


def test_a_failed_computation_is_tried_again() -> None:
    calls = []

    @_code_identity.cache_once
    def fails_once(key: str) -> str:
        calls.append(key)
        if len(calls) == 1:
            raise OSError(key)
        return key

    with pytest.raises(OSError):
        fails_once("a")
    assert fails_once("a") == "a"
