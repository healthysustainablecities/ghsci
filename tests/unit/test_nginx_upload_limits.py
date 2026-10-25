"""Tier 1 — nginx admits a large body on the upload route only, and passes it
on as it arrives (plan SEC-5).

``nginx -t`` in CI proves the file loads; this proves what it says. With
``client_max_body_size 1024m`` at server scope, every path accepted a gigabyte,
and with request buffering on, nginx stored all of it on the root disk before
the API could refuse a byte.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from ghsci.api.routes.uploads import _FORM_ENVELOPE_BYTES
from ghsci.api.upload_profiles import UPLOAD_PROFILES
from ghsci.settings.deployment import ServerSettings

pytestmark = pytest.mark.unit

_CONF = Path(__file__).resolve().parents[2] / "deploy" / "nginx" / "ghsci-app.conf"


@dataclass
class Block:
    head: list[str] = field(default_factory=list)
    directives: list[list[str]] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)


def _parse(text: str) -> Block:
    """nginx's grammar, as much of it as this file uses: ``name args;`` and
    ``name args { … }``, comments dropped."""
    tokens = re.findall(r'"[^"]*"|[{};]|[^\s{};]+', re.sub(r"#[^\n]*", "", text))
    root = Block()
    stack, words = [root], list[str]()
    for token in tokens:
        if token == ";":
            stack[-1].directives.append(words)
            words = []
        elif token == "{":
            block = Block(head=words)
            stack[-1].blocks.append(block)
            stack.append(block)
            words = []
        elif token == "}":
            stack.pop()
        else:
            words.append(token)
    return root


def _values(block: Block, name: str) -> list[list[str]]:
    return [d[1:] for d in block.directives if d[0] == name]


def _location(block: Block, *head: str) -> Block:
    found = [b for b in block.blocks if b.head == ["location", *head]]
    assert len(found) == 1, f"one `location {' '.join(head)}` expected"
    return found[0]


def _mib(size: str) -> int:
    assert size.endswith("m"), size
    return int(size[:-1])


@pytest.fixture(scope="module")
def conf() -> Block:
    return _parse(_CONF.read_text(encoding="utf-8"))


def test_every_path_but_uploads_takes_the_api_s_json_limit(conf: Block) -> None:
    assert _values(conf, "client_max_body_size") == [
        [f"{ServerSettings().body_size_limit_mb}m"]
    ]


def test_the_upload_route_takes_the_largest_profile_and_passes_it_on(
    conf: Block,
) -> None:
    app = _location(conf, "/")
    uploads = _location(app, "=", "/api/v1/uploads")
    largest = max(p.max_size_bytes for p in UPLOAD_PROFILES.values())
    (size,) = _values(uploads, "client_max_body_size")
    assert _mib(size[0]) >= math.ceil((largest + _FORM_ENVELOPE_BYTES) / 2**20)
    assert _values(uploads, "proxy_request_buffering") == [["off"]]
    # Nested: it inherits the proxy headers, and restates only proxy_pass.
    assert _values(uploads, "proxy_pass") == _values(app, "proxy_pass")
    assert _values(uploads, "proxy_set_header") == []
