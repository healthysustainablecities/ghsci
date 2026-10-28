"""One file from a ``multipart/form-data`` request, handed on as it arrives.

FastAPI's ``UploadFile`` parameter has Starlette parse the whole form before
the route runs, spooling the file into ``/tmp`` on the root disk; a size check
in the route then counts bytes already stored (plan SEC-5). This reads the
request stream itself and gives the file part's bytes to a :class:`FileSink`
chunk by chunk, so a sink that refuses stops the read at that chunk.

The form is the one the browser's ``FormData`` sends: one file part, named
anything, plus at most a few small text fields, which are read and dropped.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from python_multipart import MultipartParser
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from ghsci.api.errors import PayloadTooLargeError, UploadRejectedError

#: All the text fields of one upload together. The browser sends none.
_MAX_FIELD_BYTES = 64 * 1024
_MAX_HEADER_BYTES = 16 * 1024
_MAX_HEADERS = 32
_MAX_PARTS = 16
_MAX_BOUNDARY_BYTES = 200


class FileSink(Protocol):
    """Where the file part goes. Each call may raise to refuse the upload; the
    caller then discards whatever was written."""

    def open(self, filename: str) -> None: ...

    def write(self, data: bytes) -> None: ...

    def close(self) -> None: ...


class _Form:
    """The parser's callbacks, turned into the sink's calls in order. The
    callbacks only record (they run inside ``parser.write``, on the event
    loop); :meth:`flush` makes the calls, in a worker thread."""

    def __init__(self, sink: FileSink) -> None:
        self._sink = sink
        self._calls: list[Callable[[], None]] = []
        self._header_name = b""
        self._header_value = b""
        self._disposition = b""
        self._in_file = False
        self._field_bytes = 0
        self.files = 0
        self.complete = False
        self._parts = self._headers = self._header_bytes = 0

    def callbacks(self) -> dict[str, Callable[..., None]]:
        return {
            "on_part_begin": self._part_begin,
            "on_header_field": self._header_field,
            "on_header_value": self._header_value_part,
            "on_header_end": self._header_end,
            "on_headers_finished": self._headers_finished,
            "on_part_data": self._part_data,
            "on_part_end": self._part_end,
            "on_end": self._end,
        }

    def _end(self) -> None:
        self.complete = True

    def _part_begin(self) -> None:
        self._parts += 1
        if self._parts > _MAX_PARTS:
            raise UploadRejectedError("an upload has too many parts")
        self._disposition = b""
        self._in_file = False

    def _header_field(self, data: bytes, start: int, end: int) -> None:
        self._count_header(end - start)
        self._header_name += data[start:end]

    def _header_value_part(self, data: bytes, start: int, end: int) -> None:
        self._count_header(end - start)
        self._header_value += data[start:end]

    def _count_header(self, size: int) -> None:
        self._header_bytes += size
        if self._header_bytes > _MAX_HEADER_BYTES:
            raise UploadRejectedError("an upload's headers are too large")

    def _header_end(self) -> None:
        self._headers += 1
        if self._headers > _MAX_HEADERS:
            raise UploadRejectedError("an upload has too many headers")
        if self._header_name.lower() == b"content-disposition":
            self._disposition = self._header_value
        self._header_name = self._header_value = b""

    def _headers_finished(self) -> None:
        _, options = parse_options_header(self._disposition)
        if b"filename" not in options:
            return  # a text field
        self.files += 1
        if self.files > 1:
            raise UploadRejectedError("an upload carries one file; this one has more")
        self._in_file = True
        filename = options[b"filename"].decode("utf-8", "replace")
        self._calls.append(lambda: self._sink.open(filename))

    def _part_data(self, data: bytes, start: int, end: int) -> None:
        if self._in_file:
            chunk = data[start:end]
            self._calls.append(lambda: self._sink.write(chunk))
            return
        self._field_bytes += end - start
        if self._field_bytes > _MAX_FIELD_BYTES:
            raise UploadRejectedError("an upload's text fields are too large")

    def _part_end(self) -> None:
        if self._in_file:
            self._in_file = False
            self._calls.append(self._sink.close)

    async def flush(self) -> None:
        calls, self._calls = self._calls, []
        if calls:
            await run_in_threadpool(lambda: [call() for call in calls])


async def receive_file(
    request: Request, sink: FileSink, *, max_body_bytes: int
) -> None:
    """Stream the request's one file into ``sink``; ``UploadRejectedError``
    for a body that is not a form with exactly one file."""

    media_type, params = parse_options_header(request.headers.get("content-type"))
    boundary = params.get(b"boundary")
    if media_type != b"multipart/form-data" or not boundary:
        raise UploadRejectedError(
            "an upload is a multipart/form-data body with one file field"
        )
    if len(boundary) > _MAX_BOUNDARY_BYTES:
        raise UploadRejectedError("the multipart boundary is too large")
    form = _Form(sink)
    parser = MultipartParser(boundary, form.callbacks())  # type: ignore[arg-type]
    try:
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > max_body_bytes:
                raise PayloadTooLargeError(max_body_bytes)
            # Bound queued callbacks even if the ASGI server supplies a huge chunk.
            for offset in range(0, len(chunk), 64 * 1024):
                parser.write(chunk[offset : offset + 64 * 1024])
                await form.flush()
        parser.finalize()
        await form.flush()
    except FormParserError as exc:
        raise UploadRejectedError("the upload is not a well-formed form") from exc
    if form.files == 0:
        raise UploadRejectedError("the upload has no file")
    if not form.complete:
        raise UploadRejectedError(
            "the multipart form ended before its closing boundary"
        )


__all__ = ["FileSink", "receive_file"]
