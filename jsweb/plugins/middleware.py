import gzip
import inspect
import logging
import re
import secrets

from ..core.response import Forbidden
from ..static import serve_static

logger = logging.getLogger(__name__)


class Middleware:
    """
    Base class for ASGI middleware.

    Args:
        app: The ASGI application to wrap.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        """
        The ASGI application interface.

        Args:
            scope (dict): The ASGI connection scope.
            receive (callable): An awaitable callable to receive events.
            send (callable): An awaitable callable to send events.
        """
        await self.app(scope, receive, send)


class CSRFMiddleware(Middleware):
    """
    Middleware to protect against Cross-Site Request Forgery (CSRF) attacks.

    This middleware enforces CSRF protection for all state-changing HTTP methods
    (POST, PUT, PATCH, DELETE). It requires a valid CSRF token to be present
    in the request, either in the 'X-CSRF-Token' header or in the request body
    (JSON or Form Data).
    """

    async def __call__(self, scope, receive, send):
        """
        Validates the CSRF token for state-changing HTTP methods.

        If validation fails, it returns a 403 Forbidden response. Otherwise, it
        passes the request to the next application in the stack.

        Args:
            scope (dict): The ASGI connection scope.
            receive (callable): An awaitable callable to receive events.
            send (callable): An awaitable callable to send events.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req = scope["jsweb.request"]

        if req.method in ("POST", "PUT", "PATCH", "DELETE") and not _csrf_exempt(req):
            cookie_token = req.cookies.get("csrf_token")
            submitted_token = None

            submitted_token = req.headers.get("x-csrf-token")

            if not submitted_token:
                content_type = req.headers.get("content-type", "")

                if "application/json" in content_type:
                    try:
                        # Request.json() safely returns {} for empty/invalid bodies
                        data = await req.json()
                        submitted_token = data.get("csrf_token")
                    except Exception:
                        # If JSON parsing fails, we treat it as no token found
                        pass

                elif (
                    "application/x-www-form-urlencoded" in content_type
                    or "multipart/form-data" in content_type
                ):
                    try:
                        # Request.form() safely returns {} for empty/non-form bodies
                        form = await req.form()
                        submitted_token = form.get("csrf_token")
                    except Exception:
                        # If form parsing fails, we treat it as no token found
                        pass

            # Both the cookie token and the submitted token MUST be present and match.
            if (
                not cookie_token
                or not submitted_token
                or not secrets.compare_digest(submitted_token, cookie_token)
            ):
                # Log CSRF failure with context (but never log the actual tokens)
                client_ip = scope.get("client", ["unknown"])[0]
                logger.warning(
                    f"CSRF validation failed - Method: {req.method}, "
                    f"Path: {req.path}, Client IP: {client_ip}, "
                    f"Cookie set: {'Yes' if cookie_token else 'No'}, "
                    f"Token submitted: {'Yes' if submitted_token else 'No'}."
                )
                response = Forbidden("CSRF token missing or invalid.")
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)


def _csrf_exempt(req) -> bool:
    """API/token routes skip cookie-CSRF: config switch, path prefixes,
    per-route ``csrf_exempt=True``, or an Authorization header (bearer/API
    key clients are not cookie-authenticated, so CSRF does not apply)."""
    config = getattr(req.app, "config", None)
    if config is not None and getattr(config, "CSRF_ENABLED", True) is False:
        return True
    prefixes = getattr(config, "CSRF_EXEMPT_PATHS", ()) or ()
    if any(req.path.startswith(prefix) for prefix in prefixes):
        return True
    if "authorization" in req.headers:
        return True
    router = getattr(req.app, "router", None)
    if router is not None:
        try:
            route, _ = router.resolve_route(req.path, req.method)
            return bool(route.csrf_exempt)
        except Exception:
            # Path may match a csrf_exempt route under another method
            # (e.g. POST to a PUT-only exempt route must reach the 405).
            for route in router.endpoints.values():
                if route.csrf_exempt and route.match(req.path) is not None:
                    return True
            return False
    return False


class StaticFilesMiddleware(Middleware):
    """
    Middleware for serving static files.

    It intercepts requests that match the configured static URL paths for the main app
    and any registered blueprints, and serves the corresponding file if found.

    Args:
        app: The ASGI application to wrap.
        static_url (str): The URL prefix for the main application's static files.
        static_dir (str): The directory path for the main application's static files.
        blueprint_statics (list, optional): A list of blueprint static file configurations.
    """

    def __init__(self, app, static_url, static_dir, blueprint_statics=None):
        super().__init__(app)
        self.static_url = static_url
        self.static_dir = static_dir
        self.blueprint_statics = blueprint_statics or []

    async def __call__(self, scope, receive, send):
        """
        Handles requests for static files.

        It checks if the request path matches any of the static file URL prefixes.
        If a match is found, it attempts to serve the file. Otherwise, it passes
        the request to the next application.

        Args:
            scope (dict): The ASGI connection scope.
            receive (callable): An awaitable callable to receive events.
            send (callable): An awaitable callable to send events.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req = scope["jsweb.request"]

        # Check blueprint static files first
        for bp in self.blueprint_statics:
            if bp.static_url_path and req.path.startswith(bp.static_url_path):
                response = serve_static(req.path, bp.static_url_path, bp.static_folder)
                await response(scope, receive, send)
                return

        # Fallback to main static files
        if req.path.startswith(self.static_url):
            response = serve_static(req.path, self.static_url, self.static_dir)
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


class DBSessionMiddleware(Middleware):
    """
    Manages the lifecycle of a database session for each HTTP request.

    This middleware ensures that a SQLAlchemy session is properly handled. It commits
    the transaction if the request is successful, rolls it back upon an exception,
    and always removes the session at the end of the request.

    It only engages when a sync database has been configured via
    ``jsweb.database.init_db()`` (directly, through a ``DATABASE_URL``
    config value, or by the CLI). When no database is configured it is a
    pure pass-through: SQLAlchemy is never imported and no
    commit/rollback/remove happens per request, so apps without the
    ``jsweb[db]`` extra pay nothing for it. Async-only apps manage their
    sessions with ``jsweb.database.get_async_session()`` instead.
    """

    async def __call__(self, scope, receive, send):
        """
        Wraps the request with a database session scope.

        Args:
            scope (dict): The ASGI connection scope.
            receive (callable): An awaitable callable to receive events.
            send (callable): An awaitable callable to send events.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Cheap state check on the (SQLAlchemy-free) database module:
        # importing .database does not import SQLAlchemy.
        from ..db.database import is_db_configured

        if not is_db_configured():
            await self.app(scope, receive, send)
            return

        from ..db.database import db_session

        try:
            status_code = None

            async def send_wrapper(message):
                nonlocal status_code
                if message["type"] == "http.response.start":
                    status_code = message["status"]
                await send(message)

            await self.app(scope, receive, send_wrapper)

            # Commit only if the response status code is a success (2xx)
            # If status_code is None, it means no response was sent, which is an error state
            # or a successful response that didn't send headers yet (unlikely in a standard flow).
            # It's safer to rollback if status_code is not set or is not 2xx.
            if status_code is not None and 200 <= status_code < 300:
                db_session.commit()
            else:
                db_session.rollback()
        except Exception:
            db_session.rollback()
            raise
        finally:
            db_session.remove()


class SecurityHeadersMiddleware(Middleware):
    """
    Middleware to inject security headers into all HTTP responses.

    This middleware adds essential security headers to protect against common web
    vulnerabilities including XSS, clickjacking, MIME sniffing, and more.

    Headers added:
    - X-Content-Type-Options: nosniff
    - X-Frame-Options: DENY
    - X-XSS-Protection: 1; mode=block
    - Strict-Transport-Security: max-age=31536000; includeSubDomains
    - Referrer-Policy: strict-origin-when-cross-origin
    - Content-Security-Policy: default-src 'self'

    Args:
        app: The ASGI application to wrap.
        custom_headers (dict, optional): Custom security headers to override defaults.
    """

    DEFAULT_HEADERS = {
        "x-content-type-options": "nosniff",
        "x-frame-options": "DENY",
        "x-xss-protection": "1; mode=block",
        "strict-transport-security": "max-age=31536000; includeSubDomains",
        "referrer-policy": "strict-origin-when-cross-origin",
        # Conservative CSP - can be customized per-application
        "content-security-policy": "default-src 'self'",
    }

    def __init__(self, app, custom_headers=None):
        super().__init__(app)
        self.headers = {**self.DEFAULT_HEADERS, **(custom_headers or {})}

    async def __call__(self, scope, receive, send):
        """
        Injects security headers into the HTTP response.

        Args:
            scope (dict): The ASGI connection scope.
            receive (callable): An awaitable callable to receive events.
            send (callable): An awaitable callable to send events.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        is_https = scope.get("scheme") == "https"

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                # Add security headers to response
                headers = list(message.get("headers", []))

                # Only add headers if they don't already exist
                existing_header_names = {name.decode().lower() for name, _ in headers}

                for header_name, header_value in self.headers.items():
                    # HSTS only over HTTPS; sending it on plain HTTP is
                    # ignored by browsers and breaks local dev expectations.
                    if header_name == "strict-transport-security" and not is_https:
                        continue
                    if header_name.lower() not in existing_header_names:
                        headers.append([header_name.encode(), header_value.encode()])

                message["headers"] = headers

            await send(message)

        await self.app(scope, receive, send_wrapper)


class CORSMiddleware(Middleware):
    """Cross-Origin Resource Sharing (Starlette-compatible options)."""

    def __init__(
        self,
        app=None,
        allow_origins=(),
        allow_methods=("GET",),
        allow_headers=(),
        allow_credentials=False,
        allow_origin_regex=None,
        expose_headers=(),
        max_age=600,
    ):
        super().__init__(app)
        self.allow_origins = list(allow_origins)
        self.allow_all = "*" in self.allow_origins
        self.allow_methods = [m.upper() for m in allow_methods]
        self.allow_all_methods = "*" in self.allow_methods
        self.allow_headers = [h.lower() for h in allow_headers]
        self.allow_all_headers = "*" in self.allow_headers
        self.allow_credentials = allow_credentials
        self.allow_origin_regex = (
            re.compile(allow_origin_regex) if allow_origin_regex else None
        )
        self.expose_headers = list(expose_headers)
        self.max_age = max_age

    def _origin_allowed(self, origin):
        if self.allow_all or origin in self.allow_origins:
            return True
        return bool(
            self.allow_origin_regex and self.allow_origin_regex.fullmatch(origin)
        )

    def _cors_headers(self, origin):
        headers = []
        if self.allow_all and not self.allow_credentials:
            headers.append((b"access-control-allow-origin", b"*"))
        else:
            headers.append((b"access-control-allow-origin", origin.encode()))
            headers.append((b"vary", b"Origin"))
        if self.allow_credentials:
            headers.append((b"access-control-allow-credentials", b"true"))
        if self.expose_headers:
            headers.append(
                (
                    b"access-control-expose-headers",
                    ", ".join(self.expose_headers).encode(),
                )
            )
        return headers

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        origin = headers.get("origin")
        if origin is None or not self._origin_allowed(origin):
            await self.app(scope, receive, send)
            return

        if (
            scope.get("method") == "OPTIONS"
            and "access-control-request-method" in headers
        ):
            requested = headers["access-control-request-method"].upper()
            if not self.allow_all_methods and requested not in self.allow_methods:
                await self.app(scope, receive, send)
                return
            response_headers = self._cors_headers(origin)
            methods = (
                requested if self.allow_all_methods else ", ".join(self.allow_methods)
            )
            response_headers.append((b"access-control-allow-methods", methods.encode()))
            req_headers = headers.get("access-control-request-headers")
            if self.allow_all_headers and req_headers:
                response_headers.append(
                    (b"access-control-allow-headers", req_headers.encode())
                )
            elif self.allow_headers:
                response_headers.append(
                    (
                        b"access-control-allow-headers",
                        ", ".join(self.allow_headers).encode(),
                    )
                )
            response_headers.append(
                (b"access-control-max-age", str(self.max_age).encode())
            )
            response_headers.append((b"content-length", b"0"))
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": response_headers,
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        cors = self._cors_headers(origin)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + cors
            await send(message)

        await self.app(scope, receive, send_wrapper)


class GZipMiddleware(Middleware):
    """Compress responses with gzip when the client accepts it."""

    def __init__(self, app=None, minimum_size=500, compresslevel=6, min_size=None):
        super().__init__(app)
        self.minimum_size = min_size if min_size is not None else minimum_size
        self.min_size = self.minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        if "gzip" not in headers.get("accept-encoding", ""):
            await self.app(scope, receive, send)
            return

        start = None
        chunks = []

        async def send_wrapper(message):
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    body = b"".join(chunks)
                    resp_headers = [
                        (k, v)
                        for k, v in start.get("headers", [])
                        if k.lower() not in (b"content-length", b"content-encoding")
                    ]
                    if len(body) >= self.minimum_size:
                        body = gzip.compress(body, self.compresslevel)
                        resp_headers.append((b"content-encoding", b"gzip"))
                        resp_headers.append((b"vary", b"Accept-Encoding"))
                    resp_headers.append((b"content-length", str(len(body)).encode()))
                    await send(
                        {
                            "type": "http.response.start",
                            "status": start["status"],
                            "headers": resp_headers,
                        }
                    )
                    await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, send_wrapper)


class TrustedHostMiddleware(Middleware):
    """Reject requests whose Host header is not in ``allowed_hosts``
    (``*.example.com`` wildcards supported, Starlette-style)."""

    def __init__(self, app=None, allowed_hosts=("*",), www_redirect=False):
        super().__init__(app)
        self.allowed_hosts = list(allowed_hosts)
        self.allow_all = "*" in self.allowed_hosts
        self.www_redirect = www_redirect

    def _allowed(self, host):
        if self.allow_all:
            return True
        for pattern in self.allowed_hosts:
            if pattern.startswith("*."):
                if host.endswith(pattern[1:]) or host == pattern[2:]:
                    return True
            elif host == pattern:
                return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        host = headers.get("host", "").split(":")[0].lower()
        if self._allowed(host):
            await self.app(scope, receive, send)
            return
        body = b"Invalid host header"
        await send(
            {
                "type": "http.response.start",
                "status": 400,
                "headers": [
                    (b"content-type", b"text/plain"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class _FunctionMiddleware(Middleware):
    """Adapter for ``@app.middleware("http")`` functions:
    ``async def mw(req, call_next) -> Response``."""

    def __init__(self, app, func):
        super().__init__(app)
        self.func = func

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        req = scope.get("jsweb.request")

        async def call_next(request):
            captured = {}

            async def capture(message):
                if message["type"] == "http.response.start":
                    captured["status"] = message["status"]
                    captured["headers"] = list(message.get("headers", []))
                elif message["type"] == "http.response.body":
                    captured.setdefault("body", b"")
                    captured["body"] += message.get("body", b"")

            await self.app(scope, receive, capture)
            from ..core.response import Response

            headers = {k.decode(): v.decode() for k, v in captured.get("headers", [])}
            response = Response(
                captured.get("body", b""),
                status_code=captured.get("status", 200),
                headers=headers,
            )
            return response

        result = self.func(req, call_next)
        if inspect.isawaitable(result):
            result = await result
        await result(scope, receive, send)
