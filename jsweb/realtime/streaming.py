"""Streaming, file and Server-Sent Events responses.

All three subclass :class:`jsweb.response.Response`, so the existing
dispatcher (``isinstance(result, Response)``) and ``TestClient`` handle
them with no ``app.py`` changes::

    @app.get("/stream")
    async def stream():
        async def gen():
            for i in range(3):
                yield f"chunk {i}\\n"
        return StreamingResponse(gen(), media_type="text/plain")

    @app.get("/download")
    async def download():
        return FileResponse("report.pdf", filename="report.pdf")

    @app.get("/events")
    async def events():
        async def gen():
            yield {"event": "tick", "data": {"n": 1}}
        return EventSourceResponse(gen())

Each accepts ``background=`` (a :class:`jsweb.background.BackgroundTasks`
or any async/sync callable) which runs after the final body chunk is
sent.  Header names are normalised to lower-case in these classes.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import mimetypes
import os
import re
from email.utils import formatdate

from ..core.response import Response

__all__ = [
    "EventSourceResponse",
    "FileResponse",
    "StreamingResponse",
    "format_sse",
    "sse_event",
]

_SENTINEL = object()


def _normalise_headers(headers):
    return {str(k).lower(): str(v) for k, v in (headers or {}).items()}


async def _run_background(background) -> None:
    if background is None:
        return
    run = getattr(background, "run", None)
    if run is not None:
        await run()
    elif inspect.iscoroutinefunction(background):
        await background()
    elif callable(background):
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, background)
        if inspect.isawaitable(result):
            await result


class StreamingResponse(Response):
    """Stream an async or sync iterator of ``str``/``bytes`` chunks.

    A single ``str``/``bytes`` is treated as one chunk.  No
    ``content-length`` is sent (the length is unknown up front); chunks
    go out with ``more_body=True``.  Sync iterators are advanced in the
    threadpool so a blocking generator cannot stall the event loop.
    """

    def __init__(
        self, content, status_code=200, headers=None, media_type=None, background=None
    ):
        self.content = content
        self.background = background
        super().__init__(
            b"",
            status_code=status_code,
            headers=_normalise_headers(headers),
            content_type=media_type,
        )

    def _headers_list(self, extra=None):
        headers = dict(self.headers)
        headers.pop("content-length", None)
        if extra:
            headers.update(extra)
        pairs = [[k.encode("latin-1"), v.encode("latin-1")] for k, v in headers.items()]
        for cookie in self._cookies:
            pairs.append([b"set-cookie", cookie.encode("latin-1")])
        return pairs

    async def _send_start(self, send, status=None, extra_headers=None):
        await send(
            {
                "type": "http.response.start",
                "status": self.status_code if status is None else status,
                "headers": self._headers_list(extra_headers),
            }
        )

    @staticmethod
    def _chunk_bytes(chunk) -> bytes:
        if isinstance(chunk, str):
            return chunk.encode("utf-8")
        if isinstance(chunk, (bytes, bytearray, memoryview)):
            return bytes(chunk)
        raise TypeError(
            "StreamingResponse chunks must be str or bytes, "
            f"got {type(chunk).__name__}"
        )

    async def _iterate(self, send):
        content = self.content
        if isinstance(content, (str, bytes, bytearray)):
            chunks = [content]
            for chunk in chunks:
                await send(
                    {
                        "type": "http.response.body",
                        "body": self._chunk_bytes(chunk),
                        "more_body": True,
                    }
                )
            return
        if hasattr(content, "__aiter__"):
            async for chunk in content:
                await send(
                    {
                        "type": "http.response.body",
                        "body": self._chunk_bytes(chunk),
                        "more_body": True,
                    }
                )
            return
        iterator = iter(content)
        loop = asyncio.get_running_loop()
        while True:
            chunk = await loop.run_in_executor(None, lambda: next(iterator, _SENTINEL))
            if chunk is _SENTINEL:
                return
            await send(
                {
                    "type": "http.response.body",
                    "body": self._chunk_bytes(chunk),
                    "more_body": True,
                }
            )

    async def __call__(self, scope, receive, send):
        try:
            await self._send_start(send)
            await self._iterate(send)
            await send({"type": "http.response.body", "body": b""})
        finally:
            await _run_background(self.background)


class FileResponse(StreamingResponse):
    """Serve a file from disk, streamed in chunks.

    Sets ``content-length``, ``accept-ranges: bytes``, ``etag`` and
    ``last-modified``; honours single-range ``Range: bytes=start-end``
    requests (206, or 416 when unsatisfiable; multi-range requests get
    the full 200 body), ``If-None-Match`` (304) and ``HEAD`` (headers
    only).  ``media_type`` defaults to a guess from the extension;
    ``filename`` adds an ``attachment`` content-disposition.

    Raises :class:`FileNotFoundError` immediately for a missing path
    (and :class:`IsADirectoryError` for a directory) so mistakes fail
    in the handler, not mid-response.
    """

    def __init__(
        self,
        path,
        status_code=200,
        headers=None,
        media_type=None,
        filename=None,
        background=None,
        chunk_size=65536,
    ):
        self.path = os.fspath(path)
        stat = os.stat(self.path)  # FileNotFoundError propagates
        if os.path.isdir(self.path):
            raise IsADirectoryError(f"FileResponse path is a directory: {path}")
        self.file_size = stat.st_size
        self.chunk_size = chunk_size
        self.filename = filename
        if media_type is None:
            media_type = (
                mimetypes.guess_type(self.path)[0] or "application/octet-stream"
            )
        merged = _normalise_headers(headers)
        merged.setdefault("accept-ranges", "bytes")
        merged.setdefault("etag", f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"')
        merged.setdefault("last-modified", formatdate(stat.st_mtime, usegmt=True))
        if filename is not None:
            safe = re.sub(r'[\r\n"]', "_", str(filename))
            merged.setdefault("content-disposition", f'attachment; filename="{safe}"')
        super().__init__(
            content=(),  # body is produced by __call__, not _iterate
            status_code=status_code,
            headers=merged,
            media_type=media_type,
            background=background,
        )

    def _parse_range(self, range_header):
        """Return ``(start, end_inclusive)``, ``None`` to ignore the
        header, or raise ``ValueError`` for an unsatisfiable range."""
        if not range_header:
            return None
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match or (not match.group(1) and not match.group(2)):
            return None  # malformed / multi-range: serve full body
        start_s, end_s = match.groups()
        size = self.file_size
        if not start_s:  # suffix range: last N bytes
            suffix = int(end_s)
            if suffix == 0 or size == 0:
                raise ValueError("unsatisfiable")
            return max(size - suffix, 0), size - 1
        start = int(start_s)
        if start >= size:
            raise ValueError("unsatisfiable")
        end = int(end_s) if end_s else size - 1
        if end < start:
            raise ValueError("unsatisfiable")
        return start, min(end, size - 1)

    async def __call__(self, scope, receive, send):
        request_headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        try:
            if_none_match = request_headers.get("if-none-match")
            if if_none_match and if_none_match.strip() in (
                "*",
                self.headers.get("etag"),
            ):
                await self._send_start(send, status=304)
                await send({"type": "http.response.body", "body": b""})
                return

            try:
                byte_range = self._parse_range(request_headers.get("range"))
            except ValueError:
                await self._send_start(
                    send,
                    status=416,
                    extra_headers={
                        "content-range": f"bytes */{self.file_size}",
                        "content-length": "0",
                    },
                )
                await send({"type": "http.response.body", "body": b""})
                return

            if byte_range is None:
                start, end, status = 0, self.file_size - 1, self.status_code
                extra = {"content-length": str(self.file_size)}
            else:
                start, end = byte_range
                status = 206
                extra = {
                    "content-length": str(end - start + 1),
                    "content-range": (f"bytes {start}-{end}/{self.file_size}"),
                }
            # _send_start strips content-length by default; put it back
            # explicitly since a file's length is known.
            headers = dict(self.headers)
            headers.update(extra)
            pairs = [
                [k.encode("latin-1"), v.encode("latin-1")] for k, v in headers.items()
            ]
            for cookie in self._cookies:
                pairs.append([b"set-cookie", cookie.encode("latin-1")])
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": pairs,
                }
            )

            if scope.get("method", "GET").upper() == "HEAD" or self.file_size == 0:
                await send({"type": "http.response.body", "body": b""})
                return

            loop = asyncio.get_running_loop()
            remaining = end - start + 1
            with open(self.path, "rb") as handle:
                if start:
                    handle.seek(start)
                while remaining > 0:
                    to_read = min(self.chunk_size, remaining)
                    chunk = await loop.run_in_executor(None, handle.read, to_read)
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    await send(
                        {
                            "type": "http.response.body",
                            "body": chunk,
                            "more_body": remaining > 0,
                        }
                    )
            if remaining > 0:
                # File shrank under us; terminate the body cleanly.
                await send({"type": "http.response.body", "body": b""})
        finally:
            await _run_background(self.background)


def format_sse(data=None, event=None, id=None, retry=None, comment=None) -> str:
    """Format one Server-Sent Event.

    ``format_sse({"n": 1}, event="tick", id=7)`` produces::

        id: 7
        event: tick
        data: {"n": 1}

    (with a trailing blank line).  Non-string ``data`` is JSON-encoded;
    multi-line strings become one ``data:`` line per line, per the SSE
    spec.  ``comment="ping"`` emits a ``: ping`` heartbeat line.
    """
    lines = []
    if comment is not None:
        for line in str(comment).splitlines() or [""]:
            lines.append(f": {line}" if line else ":")
    if id is not None:
        lines.append(f"id: {id}")
    if event is not None:
        lines.append(f"event: {event}")
    if retry is not None:
        lines.append(f"retry: {int(retry)}")
    if data is not None:
        text = data if isinstance(data, str) else json.dumps(data)
        for line in text.splitlines() or [""]:
            lines.append(f"data: {line}" if line else "data:")
    return "\n".join(lines) + "\n\n"


# Friendly alias.
sse_event = format_sse


class EventSourceResponse(StreamingResponse):
    """Server-Sent Events stream (``text/event-stream``).

    Items from ``content`` (async or sync iterator) may be:

    * ``str`` -- sent as a ``data:`` event (already-formatted SSE text
      starting with ``data:``/``event:``/``:`` is passed through),
    * ``dict`` -- keys ``data``/``event``/``id``/``retry``/``comment``
      are formatted via :func:`format_sse`; a dict without those keys
      is sent as JSON ``data:``,
    * anything else JSON-serialisable -- sent as JSON ``data:``.
    """

    def __init__(self, content, status_code=200, headers=None, background=None):
        merged = _normalise_headers(headers)
        merged.setdefault("cache-control", "no-cache")
        merged.setdefault("connection", "keep-alive")
        merged.setdefault("x-accel-buffering", "no")
        super().__init__(
            content=self._format_items(content),
            status_code=status_code,
            headers=merged,
            media_type="text/event-stream",
            background=background,
        )

    @staticmethod
    def _format_item(item) -> str:
        if isinstance(item, str):
            if item.startswith(("data:", "event:", "id:", "retry:", ":")):
                return item if item.endswith("\n\n") else item.rstrip("\n") + "\n\n"
            return format_sse(item)
        if isinstance(item, dict) and (
            {"data", "event", "id", "retry", "comment"} & item.keys()
        ):
            return format_sse(
                data=item.get("data"),
                event=item.get("event"),
                id=item.get("id"),
                retry=item.get("retry"),
                comment=item.get("comment"),
            )
        return format_sse(item)

    @classmethod
    async def _format_items(cls, content):
        if isinstance(content, (str, bytes, dict)):
            yield cls._format_item(content)
            return
        if hasattr(content, "__aiter__"):
            async for item in content:
                yield cls._format_item(item)
            return
        for item in content:
            yield cls._format_item(item)
