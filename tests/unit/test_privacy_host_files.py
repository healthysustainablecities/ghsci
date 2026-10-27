"""Tier 2 — the operator-installed log files say what they claim (SEC-6).

Log retention and address truncation live partly on the host, in files this
repo ships as examples under ``deploy/`` rather than installs: nginx's
``log_format`` belongs in the ``http`` block, which ``ghsci-app.conf`` (included
inside a ``server`` block) cannot reach. Nothing on the CI runner loads them,
so these assertions are what stands between a typo and a production log that
keeps whole addresses.

No nginx here: the map's patterns are PCRE, written in the subset Python's
``re`` reads the same way (``(?P<name>…)`` groups, no quantifier braces), and
each is applied in file order exactly as nginx's map applies them.
"""

from __future__ import annotations

import configparser
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
_DOCS = Path(__file__).resolve().parents[2] / "docs"
_SNIPPET = _DEPLOY / "nginx" / "ghsci-privacy-http.conf"
_APP_CONF = _DEPLOY / "nginx" / "ghsci-app.conf"
_JOURNALD = _DEPLOY / "journald" / "ghsci-retention.conf"
_LOGROTATE = _DEPLOY / "logrotate" / "nginx"
_VARIABLE = "ghsci_client_addr"


def _code(path: Path) -> str:
    """The file without its comments."""

    return "\n".join(line.split("#", 1)[0] for line in path.read_text().splitlines())


def _map_entries() -> tuple[list[tuple[re.Pattern[str], str]], str]:
    block = re.search(
        r"map\s+\$remote_addr\s+\$" + _VARIABLE + r"\s*\{(?P<body>[^}]*)\}",
        _code(_SNIPPET),
    )
    assert block, f"no `map $remote_addr ${_VARIABLE}` block"
    entries: list[tuple[re.Pattern[str], str]] = []
    default = None
    for statement in block.group("body").split(";"):
        parts = statement.split()
        if not parts:
            continue
        source, value = parts
        if source == "default":
            default = value
        elif source.startswith("~*"):
            entries.append((re.compile(source[2:], re.IGNORECASE), value))
        elif source.startswith("~"):
            entries.append((re.compile(source[1:]), value))
        else:
            pytest.fail(f"exact-match entry {source!r} would keep a whole address")
    assert default is not None, "the map needs a default"
    return entries, default


def _substitute(value: str, captures: dict[str, str]) -> str:
    return re.sub(r"\$\{?([A-Za-z0-9_]+)\}?", lambda m: captures[m.group(1)], value)


def _truncate(address: str) -> str:
    """What nginx's map yields for ``address``: the first matching pattern's
    value, with its named captures substituted, else the default."""

    entries, default = _map_entries()
    for pattern, value in entries:
        match = pattern.search(address)
        if match:
            return _substitute(value, match.groupdict())
    return default


@pytest.mark.parametrize(
    ("address", "kept"),
    [
        ("203.0.113.195", "203.0.113.0"),
        ("10.1.2.3", "10.1.2.0"),
        ("2001:db8:85a3:8d3:1319:8a2e:370:7348", "2001:db8:85a3::"),
        ("2001:db8:85a3::8a2e:370:7334", "2001:db8:85a3::"),
        ("2001:DB8:ABCD:12::1", "2001:DB8:ABCD::"),
        ("2001:db8::1", "2001:db8::"),
        ("2001::1", "2001::"),
        ("::1", "::"),
        ("::ffff:198.51.100.23", "::ffff:198.51.100.0"),
        ("unix:", "-"),
    ],
)
def test_the_map_keeps_a_24_or_a_48_and_nothing_finer(address: str, kept: str) -> None:
    assert _truncate(address) == kept


def test_the_log_format_logs_the_truncated_address_only() -> None:
    code = _code(_SNIPPET)
    fmt = re.search(r"log_format\s+ghsci_privacy\s+(?P<body>[^;]*);", code)
    assert fmt, "no `log_format ghsci_privacy`"
    body = fmt.group("body")
    assert f"${_VARIABLE}" in body
    for whole in (
        "$remote_addr",
        "$binary_remote_addr",
        "$realip_remote_addr",
        "$http_x_forwarded_for",
        "$proxy_add_x_forwarded_for",
    ):
        assert whole not in body, f"{whole} puts the whole address back"


def test_the_snippet_is_http_level_and_leaves_access_log_to_the_vhost() -> None:
    code = _code(_SNIPPET)
    # `access_log` here would add a second log beside the distro's default
    # http-level one, so the full-address line would still be written.
    for directive in ("server", "location", "access_log"):
        assert not re.search(rf"^\s*{directive}\b", code, re.MULTILINE), directive


def test_the_app_config_never_needs_the_snippet() -> None:
    """``ghsci-app.conf`` is installed on every deploy. If it named the format,
    a box without the snippet would fail ``nginx -t`` and every deploy with it."""

    code = _code(_APP_CONF)
    assert "ghsci_privacy" not in code
    assert _VARIABLE not in code


def _days(span: str) -> int:
    match = re.fullmatch(r"(\d+)\s*(d|day|days|w|week|weeks)", span.strip())
    assert match, f"unreadable time span {span!r}"
    count, unit = int(match.group(1)), match.group(2)
    return count * (7 if unit.startswith("w") else 1)


def _journald_days() -> int:
    parser = configparser.ConfigParser()
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read_string(_JOURNALD.read_text())
    return _days(parser["Journal"]["MaxRetentionSec"])


def test_journald_and_nginx_keep_logs_for_the_same_time() -> None:
    days = _journald_days()
    rules = _code(_LOGROTATE)
    assert re.search(r"^\s*daily\s*$", rules, re.MULTILINE)
    rotate = re.search(r"^\s*rotate\s+(\d+)\s*$", rules, re.MULTILINE)
    maxage = re.search(r"^\s*maxage\s+(\d+)\s*$", rules, re.MULTILINE)
    assert rotate and maxage
    assert int(rotate.group(1)) == int(maxage.group(1)) == days


def test_deploy_tells_the_notice_the_retention_the_files_set() -> None:
    days = _journald_days()
    assert (
        f"GHSCI_PRIVACY__LOG_RETENTION_DAYS={days}" in (_DOCS / "DEPLOY.md").read_text()
    )


def test_uvicorn_writes_no_second_access_log() -> None:
    """With ``--proxy-headers`` uvicorn's own access line carries the client's
    whole address into the journal. nginx's log is the request log."""

    unit = _code(_DEPLOY / "systemd" / "ghsci-api.service")
    (exec_start,) = re.findall(r"^ExecStart=(.*)$", unit, re.MULTILINE)
    assert "--no-access-log" in exec_start.split()
