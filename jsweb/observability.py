"""Observability helpers (Phase 5): request IDs, access logs, health.

    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(AccessLogMiddleware)
    add_health_route(app)            # GET /healthz -> {"status": "ok"}

Middleware order note: ``add_middleware`` stacks last-added outermost,
so add ``AccessLogMiddleware`` *after* ``RequestIDMiddleware`` if the
log line should include the request ID (the logger reads
``scope["request_id"]``, which RequestIDMiddleware must set first).
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid

__all__ = [
    "RequestIDMiddleware",
    "AccessLogMiddleware",
    "healthz",
    "add_health_route",
]

# Accept UUIDs / ULIDs / typical trace IDs; reject anything that could
# smuggle whitespace or control characters into logs and headers.
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class RequestIDMiddleware:
    """Propagate or generate an ``X-Request-ID`` for every request.

    A valid incoming ID is kept (so IDs survive across services);
    otherwise a UUID4 is generated.  The ID is stored as
    ``scope["request_id"]`` and, when the JsWeb request object exists,
    ``req.request_id``; it is always echoed in the response header.

    Args:
        app: The ASGI application to wrap.
        header_name: Header to read/write (case-insensitive).
    """

    def __init__(self, app, header_name="X-Request-ID"):
        self.app = app
        self.header_name = header_name.lower()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = None
        for name, value in scope.get("headers", []):
            if name.decode().lower() == self.header_name:
                incoming = value.decode("latin-1").strip()
                break
        if incoming and _VALID_REQUEST_ID.match(incoming):
            request_id = incoming
        else:
            request_id = str(uuid.uuid4())

        scope["request_id"] = request_id
        req = scope.get("jsweb.request")
        if req is not None:
            req.request_id = request_id

        header = (self.header_name.encode(), request_id.encode())

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.decode().lower() != self.header_name
                ]
                headers.append(header)
                message = dict(message)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)


class AccessLogMiddleware:
    """Emit one structured JSON access-log line per HTTP request.

    Fields: ``method``, ``path``, ``status``, ``duration_ms`` and
    ``request_id`` (from ``scope["request_id"]`` when
    :class:`RequestIDMiddleware` runs outside this middleware, else
    ``null``).  Lines go to the ``jsweb.access`` logger at INFO by
    default; configure handlers/formatters on that logger as usual --
    the message itself is already JSON.

    Args:
        app: The ASGI application to wrap.
        logger: Logger (or logger name) to emit on.
        level: Logging level for the access line.
    """

    def __init__(self, app, logger=None, level=logging.INFO):
        self.app = app
        if logger is None:
            logger = logging.getLogger("jsweb.access")
        elif isinstance(logger, str):
            logger = logging.getLogger(logger)
        self.logger = logger
        self.level = level

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        status = None

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        started = time.perf_counter()
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if status is None:
                status = 500
            raise
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            self.logger.log(
                self.level,
                json.dumps(
                    {
                        "method": scope.get("method"),
                        "path": scope.get("path"),
                        "status": status,
                        "duration_ms": duration_ms,
                        "request_id": scope.get("request_id"),
                    }
                ),
            )


def healthz(req=None):
    """Health-check handler: ``GET /healthz`` -> ``{"status": "ok"}``.

    Usable directly (``healthz()``), as a route handler
    (``app.get("/healthz")(healthz)``), or via :func:`add_health_route`.
    Deliberately dependency-free: it reports process liveness, not
    database/Redis readiness -- write a custom handler for deep checks.
    """
    return {"status": "ok"}


def add_health_route(app, path="/healthz"):
    """Register :func:`healthz` on ``app`` at ``path``; return the handler.

    Uses the app's own ``app.get`` registration, so it works without
    any framework changes::

        add_health_route(app)                 # /healthz
        add_health_route(app, path="/health")
    """
    get = getattr(app, "get", None)
    if get is None:
        raise TypeError(
            "add_health_route requires an app with a .get() route "
            f"registrar, got {type(app).__name__}"
        )
    get(path)(healthz)
    return healthz
