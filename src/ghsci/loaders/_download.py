"""Shared file-I/O + HTTP-download primitives for loaders.

Single home for two patterns that were duplicated across the fetch loaders:

- :func:`atomic_write` — write to a unique temp sibling then atomically
  ``replace`` it into place, so a concurrent apply never sees a truncated file.
- :func:`download_to_file` — stream a URL to a local path with a connect/read
  split timeout and connection-establishment retries.

Both downloaders (this one and OsmLoader's) report how many bytes have arrived
through :func:`report_download_progress`, to whatever the orchestrator bound
for the task waiting on the download.

``download_to_file`` is the population + GTFS download policy (it was previously
``_population_fetch._download_to_cache``, which ``_gtfs_fetch`` reached into as a
private cross-module import). OsmLoader's Mode-B fetch keeps its OWN downloader:
it uses ``raise_for_status`` + no retry transport + interleaved MD5 verification
feeding the content-addressed artifact cache, so its retry/error semantics differ
deliberately — do not route it through here without changing its behaviour.
"""

from __future__ import annotations

import io
import ipaddress
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    import httpx

from ghsci._abort import raise_if_aborted
from ghsci.performance import current_task_performance

_PROGRESS: ContextVar[Callable[[int, int | None], None] | None] = ContextVar(
    "ghsci_download_progress", default=None
)


@contextmanager
def bind_download_progress(
    report: Callable[[int, int | None], None],
) -> Iterator[None]:
    """Send the byte count of every download in this context to ``report``.

    A contextvar like the abort check: a thread starts without it, so the
    source-prefetch threads bind their own."""
    token = _PROGRESS.set(report)
    try:
        yield
    finally:
        _PROGRESS.reset(token)


def report_download_progress(bytes_done: int, bytes_total: int | None) -> None:
    """Pass a download's bytes so far, and its size if known, to whatever is
    bound. A no-op when nothing is."""
    report = _PROGRESS.get()
    if report is not None:
        report(bytes_done, bytes_total)


def content_length(response: Any) -> int | None:
    """The response's declared body size, or None when the server gave none."""
    value = str(getattr(response, "headers", {}).get("content-length", ""))
    return int(value) if value.isdigit() else None


# ponytail: process-local single-flight only — the racers we have are the
# source-prefetch thread vs the loader in ONE worker process. Cross-process
# duplicate downloads (two projects fetching the same country raster) are
# pre-existing and already safe via .part + atomic rename. Lock entries are
# never evicted; bounded by distinct sources per process (a handful).
# upgrade: a file lock beside the .part, only if duplicate cross-process
# fetches of the same source ever cost measurable bandwidth or wall time.
_INFLIGHT_GUARD = threading.Lock()
_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}


@contextmanager
def single_flight(key: str) -> Iterator[None]:
    """Serialize concurrent fetches of the same artifact within this process.

    The caller re-checks its cache inside the lock: the second flight arrives
    after the first landed and turns into a cache hit instead of a duplicate
    HTTP request."""
    with _INFLIGHT_GUARD:
        lock = _INFLIGHT_LOCKS.setdefault(key, threading.Lock())
    with lock:
        yield


def atomic_write(dest: Path, write_fn: Callable[[Path], object]) -> None:
    """Write to a unique temp sibling of ``dest`` then atomically ``replace`` it
    into place, so a concurrent apply never sees a truncated file. ``write_fn``
    receives the temp path and writes the payload. The temp is always cleaned up. A
    uuid4 token names the temp (the prior ``id(obj)`` token recycled after GC)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + f".part-{uuid4().hex}")
    try:
        write_fn(part)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


class DownloadHTTPError(RuntimeError):
    """A download the server answered with a status other than 200.

    ``status_code`` lets a caller tell "this file does not exist" (404, final) from a
    failure worth surfacing (a 5xx, a refusal): a fetch that mosaics optional pieces
    may skip the first and must never skip the second."""

    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def without_query(url: str) -> str:
    """``url`` with no name, password, query or fragment: what may be logged or
    shown (a query string often carries a key)."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname or ''}{parts.path}"


class DownloadTooLarge(RuntimeError):
    """A download bigger than its caller's ``max_bytes``."""

    def __init__(self, label: str, max_bytes: int) -> None:
        super().__init__(f"{label} refused: larger than {max_bytes // 2**20:,} MB")


class PublicFetchRefused(RuntimeError):
    """A URL that is not an https address on the public internet."""


_PUBLIC_PORT = 443
_PUBLIC_MAX_REDIRECTS = 5


def _resolve(host: str) -> list[str]:
    return [
        str(info[4][0])
        for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    ]


def _resolve_by(host: str, deadline: float | None) -> list[str]:
    """``_resolve`` within the time left to ``deadline``: the system resolver takes
    no timeout, and during a DNS outage one lookup held a check for 17 s."""
    if deadline is None:
        return _resolve(host)
    answer: list[list[str] | OSError] = []

    def work() -> None:
        try:
            answer.append(_resolve(host))
        except OSError as exc:
            answer.append(exc)

    # ponytail: a lookup that outlasts the deadline keeps its daemon thread until
    # the resolver gives up (seconds); a resolver with a timeout if that adds up.
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(max(0.0, deadline - time.monotonic()))
    if not answer:
        raise TimeoutError(f"{host} did not resolve in time")
    if isinstance(answer[0], OSError):
        raise answer[0]
    return answer[0]


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64 or int(ip) >> 32 == 0:
            # NAT64 (RFC 6052) and the deprecated IPv4-compatible form reach the
            # IPv4 address inside, which Python's is_global does not look at.
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def _pinned(url: httpx.URL, deadline: float | None = None) -> tuple[httpx.URL, str]:
    """``url`` with its host replaced by an address that host resolves to, when
    every address it resolves to is public; and the host name itself."""
    if url.scheme != "https" or url.userinfo or (url.port or 443) != _PUBLIC_PORT:
        raise PublicFetchRefused("only https addresses on port 443 can be fetched")
    host = url.host
    try:
        addresses = _resolve_by(host, deadline)
    except TimeoutError:
        raise  # an OSError too, and not a refusal
    except OSError as exc:
        raise PublicFetchRefused(f"{host} does not resolve") from exc
    if not addresses or not all(_is_public(a) for a in addresses):
        raise PublicFetchRefused(f"{host} is not a public internet address")
    return url.copy_with(host=addresses[0]), host


@contextmanager
def open_public(
    url: str,
    *,
    timeout_s: float,
    transport: Any = None,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    content: bytes | None = None,
    deadline: float | None = None,
) -> Iterator[httpx.Response]:
    """Stream a request (a GET unless ``method`` says otherwise) of ``url`` from the
    public internet only (SSRF guard).

    Every hop must be https on port 443 to a host whose every address is
    public. The request goes to the address that was checked, so a second DNS
    answer cannot swap in a private one; ``Host`` and ``sni_hostname`` keep the
    name, so TLS still verifies the certificate against it. Redirects are
    followed by hand, each re-checked, and ``headers`` and ``content`` reach the
    first host only (a redirect is followed with a GET).

    With a ``deadline`` (``time.monotonic()``), every socket read and write,
    the connection, the TLS handshake and the response headers included, gets
    only the time left: past it the request raises ``TimeoutError``, however
    slowly the server trickles.
    """
    import httpx

    current = httpx.URL(url)
    origin = current.host
    timeout = httpx.Timeout(timeout_s, connect=min(10.0, timeout_s))
    if deadline is not None:
        transport = _with_deadline(
            transport or httpx.HTTPTransport(trust_env=False), deadline
        )
    try:
        with httpx.Client(
            transport=transport,
            follow_redirects=False,
            timeout=timeout,
            trust_env=False,
        ) as client:
            for _ in range(_PUBLIC_MAX_REDIRECTS + 1):
                # No hop starts once the deadline has passed.
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("past the deadline")
                target, host = _pinned(current, deadline)
                first = host == origin and current == httpx.URL(url)
                # The caller's headers (a key) reach its host only; a Range is no
                # credential (RFC 9110) and follows a redirect to a CDN.
                sent = {
                    name: value
                    for name, value in (headers or {}).items()
                    if host == origin or name.lower() == "range"
                }
                sent["Host"] = current.netloc.decode("ascii")
                with client.stream(
                    method if first else "GET",
                    target,
                    headers=sent,
                    content=content if first else None,
                    extensions={"sni_hostname": host},
                ) as response:
                    if not response.is_redirect:
                        yield response
                        return
                    current = current.join(response.headers["location"])
    except httpx.TimeoutException as exc:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("the server did not answer in time") from exc
        raise
    raise PublicFetchRefused(f"more than {_PUBLIC_MAX_REDIRECTS} redirects")


def _with_deadline(transport: Any, deadline: float) -> Any:
    """``transport`` with its connections opened through a network backend that
    holds every socket operation to ``deadline``. A transport without an httpcore
    pool (a test's ``MockTransport``) is returned as it is."""
    pool = getattr(transport, "_pool", None)
    backend = getattr(pool, "_network_backend", None)
    if backend is not None:
        if isinstance(backend, _DeadlineBackend):
            backend = backend.backend
        pool._network_backend = _DeadlineBackend(backend, deadline)  # type: ignore[union-attr]
    return transport


def _time_left(deadline: float, timeout: float | None) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("past the deadline")
    return left if timeout is None else min(timeout, left)


class _DeadlineStream:
    """An httpcore network stream whose every operation gets only the time left."""

    def __init__(self, stream: Any, deadline: float) -> None:
        self._stream, self._deadline = stream, deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return bytes(self._stream.read(max_bytes, _time_left(self._deadline, timeout)))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._stream.write(buffer, _time_left(self._deadline, timeout))

    def close(self) -> None:
        self._stream.close()

    def start_tls(
        self,
        ssl_context: Any,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> _DeadlineStream:
        tls = self._stream.start_tls(
            ssl_context, server_hostname, _time_left(self._deadline, timeout)
        )
        return _DeadlineStream(tls, self._deadline)

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _DeadlineBackend:
    """httpcore's network backend, with every stream it opens a :class:`_DeadlineStream`."""

    def __init__(self, backend: Any, deadline: float) -> None:
        self.backend, self._deadline = backend, deadline

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> _DeadlineStream:
        stream = self.backend.connect_tcp(
            host,
            port,
            timeout=_time_left(self._deadline, timeout),
            local_address=local_address,
            socket_options=socket_options,
        )
        return _DeadlineStream(stream, self._deadline)

    def connect_unix_socket(self, *args: Any, **kwargs: Any) -> Any:
        return self.backend.connect_unix_socket(*args, **kwargs)

    def sleep(self, seconds: float) -> None:
        self.backend.sleep(seconds)


_MAX_RANGE_READ = 64 * 2**20
"""The most one read of a :class:`RangeFile` may ask for: a GTFS zip's directory
is kilobytes, and its members are read in small blocks."""


def _check_read(size: int) -> None:
    if size > _MAX_RANGE_READ:
        raise PublicFetchRefused(
            f"a read of {size} bytes is more than {_MAX_RANGE_READ >> 20} MiB"
        )


class RangesUnsupported(PublicFetchRefused):
    """The server sends the file whole, so its members cannot be read on their own:
    it can only be checked once downloaded."""


class RangeFile(io.RawIOBase):
    """A remote file read with HTTP ``Range`` requests through
    :func:`open_public`: seekable, so ``zipfile`` can read the members it needs
    from a large zip without downloading the rest. Sequential reads double their
    span up to 4 MiB, so streaming one member does not cost a request per block.
    With a ``deadline`` (``time.monotonic()``), each request gets only the time
    left, so the reader as a whole cannot outlast it."""

    def __init__(
        self,
        url: str,
        *,
        timeout_s: float = 30.0,
        transport: Any = None,
        deadline: float | None = None,
        max_size: int = 2 * 2**30,
    ) -> None:
        self._url, self._timeout_s, self._transport = url, timeout_s, transport
        self._deadline = deadline
        self._pos = 0
        self._span = 2**16
        self._buf_start, self._buf = 0, b""
        self.size = self._get(0, 0)
        # The server states the size (Content-Range), and a zip's directory the
        # sizes the reader then asks for: both are bounded, never trusted.
        if self.size > max_size:
            raise PublicFetchRefused(f"the file is larger than {max_size >> 30} GiB")

    def _get(self, start: int, end: int) -> int:
        timeout = self._timeout_s
        if self._deadline is not None:
            timeout = min(timeout, max(0.5, self._deadline - time.monotonic()))
        with open_public(
            self._url,
            timeout_s=timeout,
            transport=self._transport,
            # The bytes as stored: a compressed answer would be expanded in
            # memory before the cap on the bytes asked for applies.
            headers={"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"},
            deadline=self._deadline,
        ) as response:
            if response.status_code != 206:
                raise RangesUnsupported("the server does not answer range requests")
            # Never more than was asked for, and never past the deadline: the
            # server chooses the body, and httpx's timeouts bound each socket
            # read, not the response.
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > end - start + 1:
                    raise PublicFetchRefused("the server sent more than was asked for")
                if self._deadline is not None and time.monotonic() > self._deadline:
                    raise TimeoutError("the file was not read in time")
            self._buf_start, self._buf = start, bytes(body)
            self.headers = response.headers
            return int(response.headers["content-range"].rsplit("/", 1)[1])

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self.size}
        self._pos = base[whence] + offset
        return self._pos

    def read(self, size: int = -1) -> bytes:
        # ``RawIOBase.read`` allocates ``size`` bytes before ``readinto`` runs.
        if size < 0:
            size = self.size - self._pos
        _check_read(size)
        return super().read(size) or b""

    def readinto(self, buffer: Any) -> int:
        """Fill ``buffer`` (to the end of the file at most), with as many range
        requests as that takes: zipfile takes a short read for a truncated file."""
        _check_read(len(buffer))
        view = memoryview(buffer).cast("B")
        filled = 0
        while filled < len(view) and self._pos < self.size:
            offset = self._pos - self._buf_start
            if not 0 <= offset < len(self._buf):
                sequential = self._pos == self._buf_start + len(self._buf)
                self._span = min(self._span * 2, 2**22) if sequential else 2**16
                end = min(self._pos + max(self._span, len(view) - filled), self.size)
                self._get(self._pos, end - 1)
                if not self._buf:
                    break  # the server sent nothing: no loop on it
                offset = 0
            data = self._buf[offset : offset + len(view) - filled]
            view[filled : filled + len(data)] = data
            filled += len(data)
            self._pos += len(data)
        return filled


def download_to_file(
    url: str,
    dest: Path,
    *,
    timeout_s: float,
    transport: Any = None,
    headers: dict[str, str] | None = None,
    label: str = "source fetch",
    max_bytes: int | None = None,
    public_only: bool = False,
    deadline_s: float | None = None,
) -> None:
    """Stream ``url`` to ``dest`` via :func:`atomic_write` (``.part`` temp then
    atomic rename). A non-200 raises ``RuntimeError`` with the URL (without its
    query, which may carry a key). ``deadline_s`` bounds the whole transfer, not
    only each read: a server that sends a byte at a time is cut off
    (``TimeoutError``).

    ``headers`` are sent to ``url``'s host only: a redirect elsewhere drops them
    (httpx itself strips only ``Authorization``, so an ``apikey`` header would
    follow a redirect to any host). ``max_bytes`` caps the body; a larger one
    raises ``DownloadTooLarge`` and lands nothing. ``public_only`` fetches
    through :func:`open_public` (https on the public internet only), for URLs
    a provider's catalogue or a user supplies.

    ``transport`` is an injection seam for tests (an ``httpx.MockTransport``);
    production passes ``None`` and gets an ``httpx.HTTPTransport(retries=3)``."""
    import httpx

    origin = httpx.URL(url).host

    def _scope_headers(request: httpx.Request) -> None:
        if request.url.host != origin:
            for name in headers or {}:
                request.headers.pop(name, None)

    # Separate connect timeout: a dead/unreachable host should fail in
    # seconds, while reads stay generous (``timeout_s``) for the large
    # country/tile payloads (~90 MB for a WorldPop per-country file).
    timeout = httpx.Timeout(timeout_s, connect=30.0)
    # Retry only connection-establishment failures (transient DNS / TCP reset
    # on a long ~90 MB transfer). HTTPTransport(retries=) does NOT retry
    # mid-body read failures or 5xx — the ``.part`` temp + atomic rename
    # already guard against partial bodies, and silently re-pulling on a 5xx
    # could mask a real upstream outage. follow_redirects + timeout live on the
    # Client (WorldPop / GHSL 30x to the actual file).
    if transport is None:
        transport = httpx.HTTPTransport(retries=3)

    @contextmanager
    def _stream() -> Iterator[Any]:
        if public_only:
            with open_public(
                url,
                timeout_s=timeout_s,
                transport=transport,
                headers=headers,
                deadline=deadline,
            ) as response:
                yield response
            return
        with (
            httpx.Client(
                transport=transport,
                follow_redirects=True,
                timeout=timeout,
                event_hooks={"request": [_scope_headers]},
            ) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            yield response

    deadline = None if deadline_s is None else time.monotonic() + deadline_s

    def _write(part: Path) -> None:
        with _stream() as response:
            if response.status_code != 200:
                raise DownloadHTTPError(
                    f"{label} failed: HTTP {response.status_code} for "
                    f"{without_query(url)}",
                    status_code=response.status_code,
                )
            total = content_length(response)
            if max_bytes is not None and (total or 0) > max_bytes:
                raise DownloadTooLarge(label, max_bytes)
            done = 0
            with part.open("wb") as fh:
                # Every network read is a chunk: the abort, the deadline and the
                # size cap are checked as bytes arrive, so a trickle cannot hold
                # a chunk (and a cancelled run) open.
                for chunk in response.iter_bytes():
                    # A cancelled run must not wait out the transfer: a slow
                    # upstream once held a Cancel for 12 minutes on a ~93 MB
                    # country file. The .part temp is discarded on the way out.
                    raise_if_aborted()
                    if deadline is not None and time.monotonic() > deadline:
                        raise TimeoutError(
                            f"{label} took longer than {deadline_s:.0f} s"
                        )
                    fh.write(chunk)
                    done += len(chunk)
                    # Content-Length can be absent or wrong; the count is not.
                    if max_bytes is not None and done > max_bytes:
                        raise DownloadTooLarge(label, max_bytes)
                    report_download_progress(done, total)

    # try/finally so a mid-transfer failure still attributes its seconds
    # (failed tasks keep partial timings); bytes only count landed payloads.
    recorder = current_task_performance()
    started = time.perf_counter()
    try:
        atomic_write(dest, _write)
    finally:
        if recorder is not None:
            recorder.add_phase("fetch_raw", time.perf_counter() - started)
    if recorder is not None:
        try:
            recorder.increment("bytes_downloaded", dest.stat().st_size)
        except OSError:
            pass
