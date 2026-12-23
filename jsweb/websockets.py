"""WebSocket support: a small ASGI wrapper in the FastAPI/Starlette shape.

Designed for the route registration ``app.py`` will wire up::

    @app.websocket("/ws/{room}")
    async def chat(websocket: WebSocket, room: str):
        await websocket.accept()
        while True:
            text = await websocket.receive_text()
            await websocket.send_text(f"echo: {text}")

The class itself is transport-only: it wraps the ASGI ``scope`` /
``receive`` / ``send`` triple, so it can be driven directly in tests
with in-memory queues and needs no server.  Typed path/query params and
``Depends()``/``Security()`` dependencies are the dispatcher's job
(``plan.py``); this object exposes the handshake data they need --
``headers``, ``query_params``, ``cookies``, ``path_params`` -- with the
same attribute names as :class:`jsweb.request.Request`, so the security
schemes in :mod:`jsweb.security_deps` accept a ``WebSocket`` wherever
they accept a request (auth on the handshake, before ``accept()``).

State rules (Starlette parity):

* ``accept()`` consumes the ``websocket.connect`` message and accepts.
  Call it before sending/receiving; sending or receiving first raises
  :class:`RuntimeError`.
* ``close(code=1000)`` before ``accept()`` rejects the handshake.
  After ``close()``, sends/receives raise :class:`RuntimeError` and a
  second ``close()`` is a no-op.
* A client disconnect during any ``receive_*`` raises
  :class:`WebSocketDisconnect` carrying the close ``code`` -- the
  normal way a handler loop ends::

      try:
          while True:
              msg = await websocket.receive_text()
              ...
      except WebSocketDisconnect:
          pass
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs

__all__ = ["WebSocket", "WebSocketDisconnect"]


class WebSocketDisconnect(Exception):
    """Raised by ``receive_*`` when the client disconnects."""

    def __init__(self, code=1000, reason=""):
        self.code = code
        self.reason = reason
        super().__init__(f"WebSocket disconnected (code={code})")


class WebSocket:
    """One websocket connection (ASGI ``scope``/``receive``/``send``)."""

    def __init__(self, scope, receive, send, path_params=None):
        self.scope = scope
        self._receive = receive
        self._send = send
        if path_params is None:
            path_params = scope.get("path_params") or {}
        self.path_params = dict(path_params)
        self.headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        query_string = scope.get("query_string", b"")
        if isinstance(query_string, bytes):
            query_string = query_string.decode("utf-8", "replace")
        self.query_multi = parse_qs(query_string, keep_blank_values=True)
        self.query_params = {key: values[0] for key, values in self.query_multi.items()}
        # Request-style aliases so security schemes / dependencies can
        # treat a WebSocket like a Request.
        self.query = self.query_params
        self.cookies = {}
        for pair in self.headers.get("cookie", "").split(";"):
            pair = pair.strip()
            if "=" in pair:
                key, value = pair.split("=", 1)
                self.cookies[key.strip()] = value.strip()
        self.app = scope.get("app")
        self._state = "connecting"  # connecting -> connected -> closed

    # -- handshake data ---------------------------------------------------
    @property
    def client(self):
        """``(host, port)`` of the client, or ``None``."""
        return self.scope.get("client")

    @property
    def server(self):
        return self.scope.get("server")

    @property
    def path(self):
        return self.scope.get("path", "/")

    @property
    def scheme(self):
        return self.scope.get("scheme", "ws")

    @property
    def subprotocols(self):
        return list(self.scope.get("subprotocols") or [])

    @property
    def accepted(self) -> bool:
        return self._state == "connected"

    @property
    def closed(self) -> bool:
        return self._state == "closed"

    # -- lifecycle ----------------------------------------------------------
    async def accept(self, subprotocol=None, headers=None) -> None:
        """Accept the handshake.  ``headers`` is a list of ``(name, value)``
        byte pairs (ASGI form) or a dict of str pairs."""
        if self._state == "connected":
            raise RuntimeError("WebSocket already accepted")
        if self._state == "closed":
            raise RuntimeError("WebSocket already closed")
        message = await self._receive()
        if message["type"] == "websocket.disconnect":
            self._state = "closed"
            raise WebSocketDisconnect(message.get("code", 1000))
        # Anything other than websocket.connect here is a protocol error
        # by the server; treat connect as the only expected message.
        raw_headers = []
        if headers:
            items = headers.items() if isinstance(headers, dict) else headers
            for key, value in items:
                raw_headers.append(
                    [
                        key.encode("latin-1") if isinstance(key, str) else key,
                        value.encode("latin-1") if isinstance(value, str) else value,
                    ]
                )
        await self._send(
            {
                "type": "websocket.accept",
                "subprotocol": subprotocol,
                "headers": raw_headers,
            }
        )
        self._state = "connected"

    async def close(self, code=1000, reason="") -> None:
        """Close the connection (or reject it, if not yet accepted)."""
        if self._state == "closed":
            return
        self._state = "closed"
        await self._send(
            {
                "type": "websocket.close",
                "code": code,
                "reason": reason,
            }
        )

    def _require_connected(self, action):
        if self._state == "connecting":
            raise RuntimeError(
                f"Cannot {action} before accept(): call await websocket.accept() first"
            )
        if self._state == "closed":
            raise RuntimeError(f"Cannot {action}: WebSocket is closed")

    # -- sending ------------------------------------------------------------
    async def send_text(self, data: str) -> None:
        self._require_connected("send")
        await self._send({"type": "websocket.send", "text": data})

    async def send_bytes(self, data: bytes) -> None:
        self._require_connected("send")
        await self._send({"type": "websocket.send", "bytes": bytes(data)})

    async def send_json(self, data) -> None:
        await self.send_text(json.dumps(data, separators=(",", ":")))

    # -- receiving ------------------------------------------------------------
    async def receive(self) -> dict:
        """Return the raw ASGI message; raises on disconnect."""
        self._require_connected("receive")
        message = await self._receive()
        if message["type"] == "websocket.disconnect":
            self._state = "closed"
            raise WebSocketDisconnect(
                message.get("code", 1000), message.get("reason", "")
            )
        return message

    async def receive_text(self) -> str:
        message = await self.receive()
        if message.get("text") is not None:
            return message["text"]
        return (message.get("bytes") or b"").decode("utf-8")

    async def receive_bytes(self) -> bytes:
        message = await self.receive()
        if message.get("bytes") is not None:
            return message["bytes"]
        return (message.get("text") or "").encode("utf-8")

    async def receive_json(self):
        message = await self.receive()
        if message.get("text") is not None:
            return json.loads(message["text"])
        return json.loads((message.get("bytes") or b"").decode("utf-8"))

    async def iter_text(self):
        """Yield text messages until the client disconnects."""
        try:
            while True:
                yield await self.receive_text()
        except WebSocketDisconnect:
            return

    async def iter_json(self):
        """Yield JSON messages until the client disconnects."""
        try:
            while True:
                yield await self.receive_json()
        except WebSocketDisconnect:
            return

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<WebSocket {self.path} state={self._state}>"

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type, handler):
        # Lets plan.py build a TypeAdapter for a
        # `websocket: WebSocket` handler parameter without crashing;
        # the plan must still special-case injection.
        from pydantic_core import core_schema

        return core_schema.any_schema()
