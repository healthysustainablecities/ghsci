"""Tier 1 — ``open_public``: only https addresses on the public internet.

Every GTFS download goes through it: the catalogue's links include publishers'
own servers, and a pasted link is a user's. A private, loopback, link-local or
shared address is refused at every hop, and the connection goes to the address
that was checked, so a second DNS answer cannot swap one in.
"""

from __future__ import annotations

import datetime
import io
import ssl
import threading
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from ghsci.loaders import _download
from ghsci.loaders._download import (
    PublicFetchRefused,
    RangeFile,
    download_to_file,
    open_public,
)

pytestmark = pytest.mark.unit

_PUBLIC = "93.184.216.34"


def _resolving(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    monkeypatch.setattr(_download, "_resolve", lambda host: list(answers))


def _ok(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"ok")

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "192.168.0.10",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        # IPv4 inside IPv6: NAT64 (RFC 6052) and the deprecated IPv4-compatible
        # form. Python calls them global; the IPv4 inside decides (OWASP SSRF).
        "64:ff9b::7f00:1",
        "64:ff9b::a9fe:a9fe",
        "::7f00:1",
    ],
)
def test_a_host_on_a_private_address_is_refused(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _resolving(monkeypatch, address)
    seen: list[httpx.Request] = []
    with (
        pytest.raises(PublicFetchRefused),
        open_public("https://feeds.example/f.zip", timeout_s=5, transport=_ok(seen)),
    ):
        pass
    assert seen == []


def test_one_private_answer_among_public_ones_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving(monkeypatch, _PUBLIC, "10.0.0.1")
    with (
        pytest.raises(PublicFetchRefused),
        open_public("https://feeds.example/f.zip", timeout_s=5, transport=_ok([])),
    ):
        pass


@pytest.mark.parametrize(
    "url",
    [
        "http://feeds.example/f.zip",
        "https://feeds.example:8443/f.zip",
        "https://user:pass@feeds.example/f.zip",
    ],
)
def test_only_https_on_port_443_without_credentials(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    _resolving(monkeypatch, _PUBLIC)
    with (
        pytest.raises(PublicFetchRefused),
        open_public(url, timeout_s=5, transport=_ok([])),
    ):
        pass


def test_the_request_goes_to_the_checked_address_under_the_hosts_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving(monkeypatch, _PUBLIC)
    seen: list[httpx.Request] = []
    with open_public(
        "https://feeds.example/a/f.zip?v=1", timeout_s=5, transport=_ok(seen)
    ) as response:
        assert response.read() == b"ok"
    (request,) = seen
    assert request.url.host == _PUBLIC
    assert request.url.path == "/a/f.zip"
    assert request.headers["host"] == "feeds.example"
    assert request.extensions["sni_hostname"] == "feeds.example"


def test_every_redirect_is_checked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _download,
        "_resolve",
        lambda host: ["169.254.169.254"] if host == "metadata.internal" else [_PUBLIC],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302, headers={"location": "https://metadata.internal/latest/"}
        )

    with (
        pytest.raises(PublicFetchRefused),
        open_public(
            "https://feeds.example/f.zip",
            timeout_s=5,
            transport=httpx.MockTransport(handler),
        ),
    ):
        pass


def test_a_redirect_loop_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolving(monkeypatch, _PUBLIC)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "/again"})

    with (
        pytest.raises(PublicFetchRefused, match="redirects"),
        open_public(
            "https://feeds.example/f.zip",
            timeout_s=5,
            transport=httpx.MockTransport(handler),
        ),
    ):
        pass
    assert len(seen) == 6


def test_caller_headers_reach_the_first_host_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving(monkeypatch, _PUBLIC)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers["host"] == "api.example":
            return httpx.Response(302, headers={"location": "https://cdn.example/f"})
        return httpx.Response(200, content=b"ok")

    with open_public(
        "https://api.example/f",
        timeout_s=5,
        transport=httpx.MockTransport(handler),
        headers={"apikey": "k", "Range": "bytes=0-9"},
    ) as response:
        response.read()
    assert [
        (r.headers["host"], r.headers.get("apikey"), r.headers.get("range"))
        for r in seen
    ] == [
        ("api.example", "k", "bytes=0-9"),
        # A Range is no credential (RFC 9110): it follows the redirect, so a feed
        # served from a CDN can still be read with range requests.
        ("cdn.example", None, "bytes=0-9"),
    ]


def test_download_to_file_public_only_refuses_a_private_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _resolving(monkeypatch, "127.0.0.1")
    with pytest.raises(PublicFetchRefused):
        download_to_file(
            "https://feeds.example/f.zip",
            tmp_path / "f.zip",
            timeout_s=5,
            transport=_ok([]),
            public_only=True,
        )
    assert not (tmp_path / "f.zip").exists()


# --- TLS still verifies the certificate against the host's name ------------------


def _self_signed(tmp_path: Path, name: str) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.fixture
def tls_server(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    cert, key = _self_signed(tmp_path, "good.test")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], cert
    finally:
        server.shutdown()
        server.server_close()


def test_tls_checks_the_certificate_against_the_host_not_the_address(
    monkeypatch: pytest.MonkeyPatch, tls_server: tuple[int, Path]
) -> None:
    port, cert = tls_server
    # Loopback stands in for the public address the name resolved to.
    _resolving(monkeypatch, "127.0.0.1")
    monkeypatch.setattr(_download, "_is_public", lambda address: True)
    monkeypatch.setattr(_download, "_PUBLIC_PORT", port)
    trust = ssl.create_default_context(cafile=str(cert))

    with open_public(
        f"https://good.test:{port}/",
        timeout_s=5,
        transport=httpx.HTTPTransport(verify=trust),
    ) as response:
        assert response.read() == b"ok"

    with (
        pytest.raises(httpx.ConnectError),
        open_public(
            f"https://evil.test:{port}/",
            timeout_s=5,
            transport=httpx.HTTPTransport(verify=trust),
        ),
    ):
        pass


# --- RangeFile ---------------------------------------------------------------


def _ranged(blob: bytes, seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        spec = request.headers.get("range", "")
        seen.append(spec)
        start, end = (int(x) for x in spec.removeprefix("bytes=").split("-"))
        end = min(end, len(blob) - 1)
        return httpx.Response(
            206,
            content=blob[start : end + 1],
            headers={"Content-Range": f"bytes {start}-{end}/{len(blob)}"},
        )

    return httpx.MockTransport(handler)


def test_zipfile_reads_one_member_of_a_remote_zip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving(monkeypatch, _PUBLIC)
    stops = b"stop_id,stop_lat,stop_lon\n" + b"s,45.0,7.0\n" * 20_000
    big = bytes(range(256)) * 40_000  # 10 MB that the reader must not fetch
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("stop_times.txt", big)
        zf.writestr("stops.txt", stops)
    blob = buffer.getvalue()
    seen: list[str] = []

    remote = RangeFile("https://feeds.example/f.zip", transport=_ranged(blob, seen))
    with zipfile.ZipFile(remote) as zf:
        assert zf.read("stops.txt") == stops

    fetched = sum(
        int(b) - int(a) + 1
        for a, b in (s.removeprefix("bytes=").split("-") for s in seen)
    )
    assert fetched < len(blob) / 2
    assert len(seen) < 20


def test_a_server_without_range_support_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving(monkeypatch, _PUBLIC)
    with pytest.raises(PublicFetchRefused, match="range"):
        RangeFile("https://feeds.example/f.zip", transport=_ok([]))


def test_a_range_answered_with_more_than_was_asked_for_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server chooses the body: one that sends a gigabyte for one byte is
    cut off at the second chunk, not read into memory."""
    _resolving(monkeypatch, _PUBLIC)

    def endless() -> Iterator[bytes]:
        while True:
            yield b"x" * 2**16

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            206, content=endless(), headers={"Content-Range": "bytes 0-0/100"}
        )

    with pytest.raises(PublicFetchRefused, match="more than"):
        RangeFile("https://feeds.example/f.zip", transport=httpx.MockTransport(handler))


def _trickle(chunks: int, pause_s: float) -> Iterator[bytes]:
    import time

    for _ in range(chunks):
        time.sleep(pause_s)
        yield b"x" * 10


def test_a_range_read_ends_at_its_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """httpx's timeouts bound each socket read; a server that trickles a byte at a
    time is cut off at the reader's deadline all the same."""
    import time

    _resolving(monkeypatch, _PUBLIC)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["range"] == "bytes=0-0":
            return httpx.Response(
                206, content=b"P", headers={"Content-Range": "bytes 0-0/100000"}
            )
        return httpx.Response(
            206,
            content=_trickle(1000, 0.02),
            headers={"Content-Range": "bytes 0-99999/100000"},
        )

    remote = RangeFile(
        "https://feeds.example/f.zip",
        transport=httpx.MockTransport(handler),
        deadline=time.monotonic() + 0.2,
    )
    remote.seek(10)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        remote.read(1000)
    assert time.monotonic() - started < 2


def test_a_download_ends_at_its_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import time

    _resolving(monkeypatch, _PUBLIC)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=_trickle(1000, 0.02))
    )
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        download_to_file(
            "https://feeds.example/f.zip",
            tmp_path / "f.zip",
            timeout_s=30,
            transport=transport,
            public_only=True,
            deadline_s=0.2,
        )
    assert time.monotonic() - started < 2
    assert not (tmp_path / "f.zip").exists()


def test_a_failed_download_names_its_url_without_the_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A query string often carries a key; the error (logged, shown) never does."""
    _resolving(monkeypatch, _PUBLIC)
    transport = httpx.MockTransport(lambda request: httpx.Response(404))
    with pytest.raises(RuntimeError) as raised:
        download_to_file(
            "https://feeds.example/f.zip?api_key=s3cret",
            tmp_path / "f.zip",
            timeout_s=5,
            transport=transport,
            public_only=True,
        )
    assert "https://feeds.example/f.zip" in str(raised.value)
    assert "s3cret" not in str(raised.value)


def test_a_zip_directory_claiming_gigabytes_is_refused_before_it_is_fetched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The zip's end record (the server's bytes) states the directory's size, and
    the reader asks for that many bytes at once: a claimed gigabyte is refused
    before any of it is requested or allocated."""
    import struct

    _resolving(monkeypatch, _PUBLIC)
    total = 3 * 2**29  # a 1.5 GiB file, as the server tells it
    end_record = struct.pack(
        "<4s4H2LH", b"PK\x05\x06", 0, 0, 1, 1, 2**30, total - 22 - 2**30, 0
    )
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        spec = request.headers["range"]
        seen.append(spec)
        first, last = (int(x) for x in spec.removeprefix("bytes=").split("-"))
        last = min(last, total - 1)
        body = bytes(
            end_record[i - (total - 22)] if i >= total - 22 else 0
            for i in range(first, last + 1)
        )
        return httpx.Response(
            206,
            content=body,
            headers={"Content-Range": f"bytes {first}-{last}/{total}"},
        )

    with pytest.raises(PublicFetchRefused, match="MiB"):
        zipfile.ZipFile(
            RangeFile(
                "https://feeds.example/f.zip", transport=httpx.MockTransport(handler)
            )
        )
    spans = [
        int(b) - int(a) + 1
        for a, b in (s.removeprefix("bytes=").split("-") for s in seen)
    ]
    assert max(spans) <= 2**16


def test_a_file_the_server_says_is_huge_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving(monkeypatch, _PUBLIC)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            206, content=b"P", headers={"Content-Range": f"bytes 0-0/{5 * 2**30}"}
        )

    with pytest.raises(PublicFetchRefused, match="GiB"):
        RangeFile("https://feeds.example/f.zip", transport=httpx.MockTransport(handler))


@pytest.fixture
def trickling_server(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    """A TLS server that sends its response headers a line every 50 ms, for ten
    seconds: each socket read gets data, so no per-read timeout ever fires."""
    import time

    cert, key = _self_signed(tmp_path, "slow.test")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                for i in range(200):
                    self.wfile.write(f"X-Slow-{i}: a\r\n".encode())
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass  # the client hung up, as it should

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], cert
    finally:
        server.shutdown()
        server.server_close()


def test_a_server_trickling_its_headers_is_cut_off_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch, trickling_server: tuple[int, Path]
) -> None:
    import time

    port, cert = trickling_server
    _resolving(monkeypatch, "127.0.0.1")
    monkeypatch.setattr(_download, "_is_public", lambda address: True)
    monkeypatch.setattr(_download, "_PUBLIC_PORT", port)
    trust = ssl.create_default_context(cafile=str(cert))
    started = time.monotonic()
    with (
        pytest.raises(TimeoutError),
        open_public(
            f"https://slow.test:{port}/",
            timeout_s=5,
            transport=httpx.HTTPTransport(verify=trust),
            deadline=time.monotonic() + 0.5,
        ),
    ):
        pass
    assert time.monotonic() - started < 3


def test_a_body_reaches_the_first_host_only(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolving(monkeypatch, _PUBLIC)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers["host"] == "api.example":
            return httpx.Response(302, headers={"location": "https://cdn.example/t"})
        return httpx.Response(200, content=b"ok")

    with open_public(
        "https://api.example/tokens",
        timeout_s=5,
        transport=httpx.MockTransport(handler),
        method="POST",
        content=b'{"refresh_token": "secret"}',
    ) as response:
        response.read()
    assert [(r.method, r.headers["host"], r.content) for r in seen] == [
        ("POST", "api.example", b'{"refresh_token": "secret"}'),
        ("GET", "cdn.example", b""),
    ]


def test_a_range_file_with_a_deadline_gives_each_request_the_time_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    _resolving(monkeypatch, _PUBLIC)
    blob = b"x" * 1000
    asked: list[float] = []
    real = _download.open_public

    def spy(url: str, **kwargs: object):  # type: ignore[no-untyped-def]
        asked.append(float(kwargs["timeout_s"]))  # type: ignore[arg-type]
        return real(url, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(_download, "open_public", spy)
    RangeFile(
        "https://feeds.example/f.zip",
        transport=_ranged(blob, []),
        deadline=time.monotonic() + 3,
    )
    # Past the deadline: the request still gets half a second, then the body
    # stops at the deadline.
    with pytest.raises(TimeoutError):
        RangeFile(
            "https://feeds.example/f.zip",
            transport=_ranged(blob, []),
            deadline=time.monotonic() - 1,
        )
    assert 2.5 < asked[0] <= 3
    assert asked[1] == 0.5


def test_a_read_gets_every_byte_it_asks_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that runs past what the reader holds fetches the rest: zipfile reads
    a member's header with one read() and calls a short one a truncated file."""
    _resolving(monkeypatch, _PUBLIC)
    blob = bytes(range(256)) * 1000
    remote = RangeFile("https://feeds.example/f.zip", transport=_ranged(blob, []))
    assert remote.read(10) == blob[:10]  # the size probe held only the first byte
    remote.seek(2**16 - 5)
    assert remote.read(30) == blob[2**16 - 5 : 2**16 + 25]


def test_a_server_sending_empty_ranges_ends_the_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolving(monkeypatch, _PUBLIC)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["range"] == "bytes=0-0":
            return httpx.Response(
                206, content=b"P", headers={"Content-Range": "bytes 0-0/1000"}
            )
        return httpx.Response(
            206, content=b"", headers={"Content-Range": "bytes 1-999/1000"}
        )

    remote = RangeFile(
        "https://feeds.example/f.zip", transport=httpx.MockTransport(handler)
    )
    assert remote.read(100) == b"P"


def test_no_hop_starts_once_the_deadline_has_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolving a name is outside the socket deadline; a request whose deadline
    has passed does not resolve, let alone connect."""
    import time

    resolved: list[str] = []
    monkeypatch.setattr(
        _download, "_resolve", lambda host: resolved.append(host) or [_PUBLIC]
    )
    with (
        pytest.raises(TimeoutError),
        open_public(
            "https://feeds.example/f.zip",
            timeout_s=5,
            transport=_ok([]),
            deadline=time.monotonic() - 1,
        ),
    ):
        pass
    assert resolved == []


def test_an_abort_stops_a_trickling_download_without_waiting_for_a_chunk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The abort is checked on every network read, not once per mebibyte: a
    server that trickles cannot hold a cancelled download."""
    import time

    from ghsci._abort import IndicatorAbortedError, bind_abort_check

    _resolving(monkeypatch, _PUBLIC)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=_trickle(1000, 0.02))
    )
    started = time.monotonic()
    with (
        bind_abort_check(lambda: time.monotonic() - started > 0.2),
        pytest.raises(IndicatorAbortedError),
    ):
        download_to_file(
            "https://feeds.example/f.zip",
            tmp_path / "f.zip",
            timeout_s=30,
            transport=transport,
            public_only=True,
        )
    assert time.monotonic() - started < 2


def test_a_range_read_asks_for_the_bytes_as_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Accept-Encoding: identity``: a compressed answer would be expanded in
    memory before the cap on the bytes asked for could apply."""
    _resolving(monkeypatch, _PUBLIC)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            206, content=b"P", headers={"Content-Range": "bytes 0-0/10"}
        )

    RangeFile("https://feeds.example/f.zip", transport=httpx.MockTransport(handler))
    assert [r.headers.get("accept-encoding") for r in seen] == ["identity"]


def test_a_slow_name_lookup_ends_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The system resolver takes no timeout: a lookup that hangs held the whole
    request past its deadline."""
    import time

    def slow(host: str) -> list[str]:
        time.sleep(2.0)
        return [_PUBLIC]

    monkeypatch.setattr(_download, "_resolve", slow)
    started = time.monotonic()
    with (
        pytest.raises(TimeoutError),
        _download.open_public(
            "https://feeds.example.org/gtfs.zip",
            timeout_s=5,
            deadline=time.monotonic() + 0.3,
        ),
    ):
        pass
    assert time.monotonic() - started < 1.0
