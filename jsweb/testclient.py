"""TestClient: synchronous in-process client for JsWeb apps.

No network, no server: each request is a direct ASGI call, so tests run
at framework speed.  API mirrors httpx / Starlette's TestClient::

    client = TestClient(app)
    r = client.get("/users/42", params={"q": "x"})
    assert r.status_code == 200 and r.json() == {...}

Use as a context manager to run lifespan startup/shutdown::

    with TestClient(app) as client:
        ...
"""

from __future__ import annotations

import asyncio
import json as _json
from urllib.parse import urlencode, urlsplit

__all__ = ["TestClient"]


class _Response:
    def __init__(self, status_code, headers, body):
        self.status_code = status_code
        self.headers = headers  # dict, lower-cased keys
        self.content = body
        self.text = body.decode("utf-8", "replace")

    def json(self):
        return _json.loads(self.content)

    @property
    def is_success(self):
        return 200 <= self.status_code < 300

    def __repr__(self):  # pragma: no cover
        return f"<Response [{self.status_code}]>"


class TestClient:
    def __init__(self, app, base_url="http://testserver", raise_server_exceptions=True):
        self.app = app
        self.base_url = base_url
        self.raise_server_exceptions = raise_server_exceptions
        self.cookies = {}
        self._lifespan_task = None
        self._lifespan_queue = None
        self._loop = None

    # -- lifespan ---------------------------------------------------------
    def __enter__(self):
        self._loop = asyncio.new_event_loop()
        self._lifespan_queue = asyncio.Queue()
        scope = {"type": "lifespan", "asgi": {"version": "3.0"}}
        sent = []

        async def receive():
            return await self._lifespan_queue.get()

        async def send(message):
            sent.append(message)

        self._lifespan_task = self._loop.create_task(self.app(scope, receive, send))
        self._loop.run_until_complete(
            self._lifespan_queue.put({"type": "lifespan.startup"})
        )
        # Let startup complete
        for _ in range(100):
            self._loop.run_until_complete(asyncio.sleep(0))
            if any(m["type"] == "lifespan.startup.complete" for m in sent):
                break
            if any(m["type"] == "lifespan.startup.failed" for m in sent):
                raise RuntimeError("Lifespan startup failed")
        return self

    def __exit__(self, *exc):
        if self._loop is not None:
            self._loop.run_until_complete(
                self._lifespan_queue.put({"type": "lifespan.shutdown"})
            )
            try:
                self._loop.run_until_complete(
                    asyncio.wait_for(self._lifespan_task, timeout=5)
                )
            except Exception:
                self._lifespan_task.cancel()
            self._loop.close()
            self._loop = None
        return False

    # -- requests ---------------------------------------------------------
    def request(
        self,
        method,
        url,
        *,
        params=None,
        json=None,
        data=None,
        headers=None,
        cookies=None,
        content=None,
    ):
        split = urlsplit(url)
        path = split.path or "/"
        query = split.query
        if params:
            extra = urlencode(params, doseq=True)
            query = f"{query}&{extra}" if query else extra

        body = b""
        hdrs = {"host": "testserver"}
        if json is not None:
            body = _json.dumps(json).encode()
            hdrs["content-type"] = "application/json"
        elif data is not None:
            if isinstance(data, dict):
                body = urlencode(data, doseq=True).encode()
                hdrs["content-type"] = "application/x-www-form-urlencoded"
            else:
                body = data.encode() if isinstance(data, str) else data
        elif content is not None:
            body = content.encode() if isinstance(content, str) else content
        if headers:
            hdrs.update({k.lower(): v for k, v in headers.items()})
        jar = dict(self.cookies)
        if cookies:
            jar.update(cookies)
        if jar and "cookie" not in hdrs:
            hdrs["cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        hdrs.setdefault("content-length", str(len(body)))

        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": [(k.encode(), v.encode()) for k, v in hdrs.items()],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
        sent = []
        delivered = False

        async def receive():
            nonlocal delivered
            if delivered:
                return {"type": "http.disconnect"}
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)

        async def run():
            await self.app(scope, receive, send)

        if self._loop is not None and not self._loop.is_closed():
            self._loop.run_until_complete(run())
        else:
            asyncio.run(run())

        status = 500
        resp_headers = {}
        resp_body = b""
        for message in sent:
            if message["type"] == "http.response.start":
                status = message["status"]
                for k, v in message.get("headers", []):
                    key = k.decode().lower()
                    value = v.decode()
                    if key == "set-cookie":
                        pair = value.split(";", 1)[0]
                        if "=" in pair:
                            name, val = pair.split("=", 1)
                            self.cookies[name.strip()] = val.strip()
                    resp_headers[key] = value
            elif message["type"] == "http.response.body":
                resp_body += message.get("body", b"")
        return _Response(status, resp_headers, resp_body)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)

    def patch(self, url, **kw):
        return self.request("PATCH", url, **kw)

    def head(self, url, **kw):
        return self.request("HEAD", url, **kw)

    def websocket_connect(self, url, headers=None, cookies=None):
        """Context manager for testing @app.websocket routes::

        with client.websocket_connect("/ws") as ws:
            ws.send_text("hi")
            assert ws.receive_text() == "echo: hi"
        """
        return _WebSocketTestSession(self, url, headers, cookies)

    def options(self, url, **kw):
        return self.request("OPTIONS", url, **kw)


class _WebSocketTestSession:
    """Sync websocket session returned by TestClient.websocket_connect()."""

    def __init__(self, client, url, headers=None, cookies=None):
        self._client = client
        self._url = url
        self._headers = headers or {}
        self._cookies = cookies
        self._closed = False
        import queue as _queue

        self._to_app = _queue.Queue()
        self._from_app = _queue.Queue()

    def __enter__(self):
        import threading

        split = urlsplit(self._url)
        hdrs = {"host": "testserver"}
        hdrs.update({k.lower(): v for k, v in self._headers.items()})
        jar = dict(self._client.cookies)
        if self._cookies:
            jar.update(self._cookies)
        if jar:
            hdrs["cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "ws",
            "path": split.path or "/",
            "raw_path": (split.path or "/").encode(),
            "query_string": split.query.encode(),
            "root_path": "",
            "headers": [(k.encode(), str(v).encode()) for k, v in hdrs.items()],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
            "subprotocols": [],
        }
        self._to_app.put({"type": "websocket.connect"})

        def runner():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def receive():
                return await loop.run_in_executor(None, self._to_app.get)

            async def send(message):
                self._from_app.put(message)

            try:
                loop.run_until_complete(self._client.app(scope, receive, send))
            except Exception:
                pass
            finally:
                self._from_app.put({"type": "websocket.close", "code": 1000})
                loop.close()

        self._thread = threading.Thread(target=runner, daemon=True)
        self._thread.start()
        msg = self._next_message()
        if msg["type"] == "websocket.close":
            self._closed = True
            raise RuntimeError(
                f"WebSocket handshake rejected (close code {msg.get('code')})"
            )
        return self

    def _next_message(self):
        return self._from_app.get(timeout=10)

    def send_text(self, text):
        self._to_app.put({"type": "websocket.receive", "text": text})

    def send_json(self, data):
        self.send_text(_json.dumps(data))

    def send_bytes(self, data):
        self._to_app.put({"type": "websocket.receive", "bytes": data})

    def receive(self):
        msg = self._next_message()
        if msg["type"] == "websocket.close":
            self._closed = True
            from .realtime.websockets import WebSocketDisconnect

            raise WebSocketDisconnect(msg.get("code", 1000))
        return msg

    def receive_text(self):
        return self.receive().get("text", "")

    def receive_json(self):
        return _json.loads(self.receive_text())

    def receive_bytes(self):
        return self.receive().get("bytes", b"")

    def close(self, code=1000):
        if not self._closed:
            self._to_app.put({"type": "websocket.disconnect", "code": code})
            self._closed = True

    def __exit__(self, *exc):
        self.close()
        self._thread.join(timeout=5)
        return False
