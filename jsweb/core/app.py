import asyncio
import dataclasses
import html as _html
import inspect
import logging
import os
import secrets
import types

from ..authn.auth import get_current_user, init_auth
from ..plugins.middleware import (
    CSRFMiddleware,
    DBSessionMiddleware,
    StaticFilesMiddleware,
)
from .blueprints import Blueprint
from .params import HTTPException, RequestValidationError
from .plan import run_plan
from .request import Request
from .response import HTMLResponse, JSONResponse, Response, configure_template_env
from .routing import MethodNotAllowed, NotFound, Router

logger = logging.getLogger(__name__)

__all__ = ["JsWebApp"]

# Sentinel distinguishing "not passed" (fall back to config/default) from
# an explicit None (disable that docs URL).
_UNSET = object()

_DOCS_ENDPOINTS = {
    "docs": "jsweb_docs_swagger_ui",
    "redoc": "jsweb_docs_redoc",
    "rapidoc": "jsweb_docs_rapidoc",
    "openapi": "jsweb_docs_openapi_json",
}


class JsWebApp:
    """The main application class for the JsWeb framework.

    Backwards compatible: ``JsWebApp(config)`` with ``@app.route`` and
    ``(req, **path_params)`` handlers works exactly as before.  New
    FastAPI-style usage needs no config at all::

        app = JsWebApp()

        @app.get("/users/{uid}")
        async def user(uid: int, q: str = "x"):
            return {"id": uid, "q": q}
    """

    def __init__(
        self,
        config=None,
        *,
        lifespan=None,
        title=_UNSET,
        version=_UNSET,
        description=_UNSET,
        docs_url=_UNSET,
        redoc_url=_UNSET,
        openapi_url=_UNSET,
        dependencies=None,
    ):
        """Create the app. Interactive docs are automatic, FastAPI-style:
        ``/docs`` (Swagger UI), ``/redoc`` and ``/openapi.json`` are served
        with no extra setup call. Pass ``docs_url=None`` / ``redoc_url=None``
        / ``openapi_url=None`` to disable each one (e.g. in production), or
        custom paths to move them. ``title``/``version``/``description``
        feed the OpenAPI ``info`` block (defaults: ``"JsWeb"`` / ``"1.0.0"``
        / ``""`` — the *API's* version, not the framework's).

        Legacy ``JsWebApp(config)`` apps get the same automatic docs;
        config keys ``ENABLE_OPENAPI_DOCS`` (False disables all),
        ``API_TITLE``, ``API_VERSION``, ``API_DESCRIPTION``,
        ``OPENAPI_DOCS_URL``, ``OPENAPI_REDOC_URL`` and ``OPENAPI_JSON_URL``
        are honoured when the matching constructor argument is not passed.

        Cost: docs are three ordinary static routes (O(1) dict lookup,
        no per-request branch) and the schema is built lazily on first
        docs access, then cached until routes change — normal requests
        never pay for documentation.
        """
        self.router = Router()
        self.template_filters = {}
        self.config = config if config is not None else types.SimpleNamespace()
        cfg = self.config
        self.title = self._pick(title, cfg, ("API_TITLE", "OPENAPI_TITLE"), "JsWeb")
        self.version = self._pick(version, cfg, ("API_VERSION",), "1.0.0")
        self.description = self._pick(description, cfg, ("API_DESCRIPTION",), "")
        docs_enabled = getattr(cfg, "ENABLE_OPENAPI_DOCS", True)
        if getattr(cfg, "DOCS_ENABLED", True) is False:
            docs_enabled = False
        self.docs_url = self._pick(
            docs_url, cfg, ("OPENAPI_DOCS_URL",), "/docs" if docs_enabled else None
        )
        self.redoc_url = self._pick(
            redoc_url, cfg, ("OPENAPI_REDOC_URL",), "/redoc" if docs_enabled else None
        )
        self.openapi_url = self._pick(
            openapi_url,
            cfg,
            ("OPENAPI_JSON_URL",),
            "/openapi.json" if docs_enabled else None,
        )
        self.rapidoc_url = None
        self._legacy_docs = False  # setup_openapi_docs() merge mode
        self._openapi_cache = None  # (key, spec, body_bytes)
        self._docs_html_cache = {}
        self.blueprints_with_static_files = []
        self._middleware_stack = None
        self._user_middleware = []  # [(cls, args, kwargs)]
        self.exception_handlers = {}  # exc class | status int -> handler
        self.dependency_overrides = {}
        self._app_dependencies = list(dependencies or [])
        self._lifespan_factory = lifespan
        self._lifespan_ctx = None
        self._startup_handlers = []
        self._shutdown_handlers = []
        self._websocket_routes = []  # [(Route, plan)]
        self._init_from_config()
        self._register_docs_routes()

    @staticmethod
    def _pick(value, cfg, config_keys, default):
        if value is not _UNSET:
            return value
        for key in config_keys:
            if hasattr(cfg, key):
                return getattr(cfg, key)
        return default

    # -- config / init ---------------------------------------------------
    def _init_from_config(self):
        template_paths = []
        if hasattr(self.config, "TEMPLATE_FOLDER") and hasattr(self.config, "BASE_DIR"):
            user_template_path = os.path.join(
                self.config.BASE_DIR, self.config.TEMPLATE_FOLDER
            )
            if os.path.isdir(user_template_path):
                template_paths.append(user_template_path)
        lib_template_path = os.path.join(os.path.dirname(__file__), "..", "templates")
        if os.path.isdir(lib_template_path):
            template_paths.append(lib_template_path)
        if template_paths:
            configure_template_env(template_paths)

        if hasattr(self.config, "SECRET_KEY"):
            init_auth(self.config.SECRET_KEY, self._get_actual_user_loader())

        # Database is optional (Phase 2): only touch SQLAlchemy when the
        # config defines DATABASE_URL.
        database_url = getattr(self.config, "DATABASE_URL", None)
        if database_url:
            from ..db.database import (
                init_async_db,
                init_db,
                is_async_db_configured,
                is_db_configured,
            )

            scheme = database_url.split("://", 1)[0]
            async_drivers = ("aiosqlite", "asyncpg", "aiomysql", "asyncmy")
            if any(f"+{driver}" in scheme for driver in async_drivers):
                if not is_async_db_configured():
                    init_async_db(
                        database_url,
                        echo=getattr(self.config, "SQLALCHEMY_ECHO", False),
                    )
            elif not is_db_configured():
                init_db(
                    database_url,
                    echo=getattr(self.config, "SQLALCHEMY_ECHO", False),
                )

    def _get_actual_user_loader(self):
        if hasattr(self, "_user_loader_callback") and self._user_loader_callback:
            return self._user_loader_callback
        return self.user_loader

    def user_loader(self, user_id: int):
        try:
            from models import User

            return User.query.get(user_id)
        except (ImportError, AttributeError):
            return None

    # -- routing ---------------------------------------------------------
    def _route_decorator(self, path, methods, endpoint=None, **options):
        # A user route for a docs URL wins over the automatic docs route.
        if methods is None or "GET" in [m.upper() for m in methods]:
            for kind, url in (
                ("docs", self.docs_url),
                ("redoc", self.redoc_url),
                ("rapidoc", self.rapidoc_url),
                ("openapi", self.openapi_url),
            ):
                if url and path == url:
                    self.router.remove_route(_DOCS_ENDPOINTS[kind])
        return self.router.route(path, methods, endpoint, **options)

    def route(self, path, methods=None, endpoint=None, **options):
        return self._route_decorator(path, methods, endpoint, **options)

    def _method_route(self, method):
        def decorator(path, **options):
            return self._route_decorator(path, [method], **options)

        return decorator

    def get(self, path, **options):
        return self._route_decorator(path, ["GET"], **options)

    def post(self, path, **options):
        return self._route_decorator(path, ["POST"], **options)

    def put(self, path, **options):
        return self._route_decorator(path, ["PUT"], **options)

    def delete(self, path, **options):
        return self._route_decorator(path, ["DELETE"], **options)

    def patch(self, path, **options):
        return self._route_decorator(path, ["PATCH"], **options)

    def head(self, path, **options):
        return self._route_decorator(path, ["HEAD"], **options)

    def options(self, path, **options):
        return self._route_decorator(path, ["OPTIONS"], **options)

    def websocket(self, path, **options):
        """Register a WebSocket route: ``@app.websocket("/ws")`` with
        ``async def handler(websocket)``; typed path/query params and
        Depends/Security dependencies work as on HTTP routes."""

        def decorator(handler):
            from .routing import Route

            route = Route(
                path,
                handler,
                ["WEBSOCKET"],
                options.pop("endpoint", None) or handler.__name__,
                **options,
            )
            self._websocket_routes.append((route, route.plan))
            return handler

        return decorator

    def register_blueprint(self, blueprint: Blueprint):
        """Registers a blueprint with the application."""
        for entry in blueprint.routes:
            path, handler, methods, endpoint = entry[:4]
            options = entry[4] if len(entry) > 4 else {}
            full_path = path
            if blueprint.url_prefix:
                full_path = f"{blueprint.url_prefix.rstrip('/')}/{path.lstrip('/')}"
            full_endpoint = f"{blueprint.name}.{endpoint}"
            if not methods or "GET" in [m.upper() for m in methods]:
                for kind, url in (
                    ("docs", self.docs_url),
                    ("redoc", self.redoc_url),
                    ("rapidoc", self.rapidoc_url),
                    ("openapi", self.openapi_url),
                ):
                    if url and full_path == url:
                        self.router.remove_route(_DOCS_ENDPOINTS[kind])
            self.router.add_route(
                full_path, handler, methods, endpoint=full_endpoint, **options
            )
        if blueprint.static_folder:
            self.blueprints_with_static_files.append(blueprint)
            self._middleware_stack = None

    # APIRouter-style alias
    include_router = register_blueprint

    def filter(self, name):
        def decorator(func):
            self.template_filters[name] = func
            return func

        return decorator

    # -- middleware / exceptions / lifespan ------------------------------
    def add_middleware(self, middleware_cls, *args, **kwargs):
        """Add ASGI middleware. Last added runs outermost (Starlette order)."""
        self._user_middleware.append((middleware_cls, args, kwargs))
        self._middleware_stack = None

    def middleware(self, kind="http"):
        """Decorator form: ``@app.middleware("http")`` with
        ``async def mw(req, call_next)``."""

        def decorator(func):
            from ..plugins.middleware import _FunctionMiddleware

            self.add_middleware(_FunctionMiddleware, func)
            return func

        return decorator

    def exception_handler(self, exc):
        def decorator(func):
            self.exception_handlers[exc] = func
            return func

        return decorator

    def add_exception_handler(self, exc, handler):
        self.exception_handlers[exc] = handler

    def on_startup(self, func):
        self._startup_handlers.append(func)
        return func

    def on_shutdown(self, func):
        self._shutdown_handlers.append(func)
        return func

    def add_event_handler(self, event, func):
        if event == "startup":
            self._startup_handlers.append(func)
        elif event == "shutdown":
            self._shutdown_handlers.append(func)
        else:
            raise ValueError(f"Unknown event {event!r}")

    # -- response conversion ---------------------------------------------
    def _to_response(self, result, route):
        if isinstance(result, Response):
            return result
        status_code = route.status_code if route is not None else 200
        if isinstance(result, str):
            return HTMLResponse(result, status_code=status_code)
        if isinstance(result, (bytes, bytearray)):
            return Response(bytes(result), status_code=status_code)
        if result is None:
            if status_code == 204:
                return Response(b"", status_code=204)
            return JSONResponse(None, status_code=status_code)
        # dict / list / Pydantic model / dataclass / scalar -> JSON
        if route is not None and route.response_model is not None:
            from .plan import _adapter

            adapter = _adapter(route.response_model)
            validated = adapter.validate_python(result)
            data = adapter.dump_python(validated, mode="json")
            return JSONResponse(data, status_code=status_code)
        if hasattr(result, "model_dump"):
            result = result.model_dump(mode="json")
        elif dataclasses.is_dataclass(result) and not isinstance(result, type):
            result = dataclasses.asdict(result)
        return JSONResponse(result, status_code=status_code)

    async def _handle_exception(self, req, exc):
        """Return a Response for exc via registered handlers or defaults.
        Never leaks stack traces / internals in 500 bodies."""
        handler = None
        if isinstance(exc, HTTPException):
            handler = self.exception_handlers.get(exc.status_code)
        if handler is None:
            for cls in type(exc).__mro__:
                if cls in self.exception_handlers:
                    handler = self.exception_handlers[cls]
                    break
        if handler is not None:
            if inspect.iscoroutinefunction(handler):
                result = await handler(req, exc)
            else:
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(None, handler, req, exc)
            return self._to_response(result, None)

        if isinstance(exc, RequestValidationError):
            return JSONResponse({"detail": exc.errors}, status_code=422)
        if isinstance(exc, HTTPException):
            detail = exc.detail
            if detail is None:
                from .response import HTTP_STATUS_CODES

                detail = HTTP_STATUS_CODES.get(exc.status_code, "Error")
            return JSONResponse(
                {"detail": detail},
                status_code=exc.status_code,
                headers=dict(exc.headers),
            )
        logger.exception("Unhandled exception in JsWeb handler")
        return JSONResponse({"detail": "Internal Server Error"}, status_code=500)

    async def _run_app_dependencies(self, req, path_params):
        """App/router-level Depends() that run for side effects."""
        deps = list(self._app_dependencies)
        if not deps:
            return None
        from .params import Depends
        from .plan import _Dependency, _resolve_dependency

        cache, cleanups, errors = {}, [], []
        for item in deps:
            dependency = item.dependency if isinstance(item, Depends) else item
            dep = _Dependency("", dependency, True, frozenset(path_params))
            await _resolve_dependency(dep, req, path_params, cache, cleanups, errors)
        if errors:
            raise RequestValidationError(errors)
        return cleanups

    async def _asgi_app_handler(self, scope, receive, send):
        req = scope["jsweb.request"]
        route = None
        cleanups = None
        try:
            try:
                route, params = self.router.resolve_route(req.path, req.method)
            except NotFound:
                raise HTTPException(404, "Not Found") from None
            except MethodNotAllowed as exc:
                raise HTTPException(
                    405,
                    "Method Not Allowed",
                    headers={"allow": ", ".join(exc.allowed_methods)},
                ) from None
            # Route-level dependencies (side-effect Depends list)
            route_deps = route.dependencies
            if route_deps or self._app_dependencies:
                saved = self._app_dependencies
                self._app_dependencies = saved + list(route_deps)
                try:
                    cleanups = await self._run_app_dependencies(req, params)
                finally:
                    self._app_dependencies = saved
            scope["path_params"] = params
            result = await run_plan(route.plan, req, params)
            response = self._to_response(result, route)
        except Exception as exc:
            response = await self._handle_exception(req, exc)
        finally:
            if cleanups:
                for gen in reversed(cleanups):
                    try:
                        if inspect.isasyncgen(gen):
                            try:
                                await gen.__anext__()
                            except StopAsyncIteration:
                                pass
                        else:
                            try:
                                next(gen)
                            except StopIteration:
                                pass
                    except Exception:
                        pass

        if getattr(req, "new_csrf_token_generated", False):
            # httponly=False so JavaScript can read it for AJAX requests.
            # Secure flag follows the scheme: on for https, off for local http.
            response.set_cookie(
                "csrf_token",
                req.csrf_token,
                httponly=False,
                samesite="Strict",
                secure=(scope.get("scheme") == "https"),
            )
        # Signed-cookie session: persist only when mutated.
        secret = getattr(self.config, "SECRET_KEY", None)
        if secret:
            from ..authn.security_deps import SESSION_COOKIE_NAME, encode_session

            original = scope.get("jsweb.session_original", {})
            if req.session != original:
                if req.session:
                    response.set_cookie(
                        SESSION_COOKIE_NAME,
                        encode_session(req.session, secret),
                        httponly=True,
                        samesite="Lax",
                        secure=(scope.get("scheme") == "https"),
                    )
                elif SESSION_COOKIE_NAME in req.cookies:
                    response.delete_cookie(SESSION_COOKIE_NAME)
        await response(scope, receive, send)
        # Background tasks run after the response is sent.
        tasks = scope.get("jsweb.background_tasks")
        if tasks is not None and len(tasks):
            await tasks.run()
        bg = getattr(response, "background", None)
        # Streaming/File/SSE responses run their own background= already.
        if type(response).__module__ in ("jsweb.streaming", "jsweb.realtime.streaming"):
            bg = None
        if bg is not None and bg is not tasks:
            run = getattr(bg, "run", None)
            if run is not None:
                await run()
            elif callable(bg):
                result = bg()
                if inspect.isawaitable(result):
                    await result
        from ..authn.security_deps import run_security_cleanups

        await run_security_cleanups(req)

    async def _websocket_handler(self, scope, receive, send):
        from ..realtime.websockets import WebSocket, WebSocketDisconnect

        path = scope.get("path", "/")
        for route, plan in self._websocket_routes:
            params = route.match(path)
            if params is None:
                continue
            scope["path_params"] = params
            scope["app"] = self
            ws = WebSocket(scope, receive, send, path_params=params)
            try:
                await run_plan(plan, ws, params)
            except WebSocketDisconnect:
                pass
            except HTTPException as exc:
                if not ws.accepted:
                    await ws.close(code=4400 + max(0, exc.status_code - 400))
                else:
                    await ws.close(code=1011)
            except Exception:
                logger.exception("Unhandled exception in WebSocket handler")
                try:
                    await ws.close(code=1011)
                except Exception:
                    pass
            finally:
                from ..authn.security_deps import run_security_cleanups

                await run_security_cleanups(ws)
            return
        await WebSocket(scope, receive, send).close(code=4404)

    def _build_middleware_stack(self):
        """Build the middleware chain once, not per request.

        Order: user middleware (last added outermost) -> CSRF ->
        StaticFiles -> DBSession -> route handler.  Security headers are
        added when config SECURITY_HEADERS is true (default on when a
        SECRET_KEY is configured, i.e. cookie/session apps).
        """
        static_url = getattr(self.config, "STATIC_URL", "/static")
        static_dir = getattr(self.config, "STATIC_DIR", "static")
        handler = DBSessionMiddleware(self._asgi_app_handler)
        handler = StaticFilesMiddleware(
            handler,
            static_url,
            static_dir,
            blueprint_statics=self.blueprints_with_static_files,
        )
        handler = CSRFMiddleware(handler)
        security_headers = getattr(self.config, "SECURITY_HEADERS", None)
        if security_headers is None:
            security_headers = hasattr(self.config, "SECRET_KEY")
        if security_headers:
            from ..plugins.middleware import SecurityHeadersMiddleware

            handler = SecurityHeadersMiddleware(handler)
        for cls, args, kwargs in self._user_middleware:
            handler = cls(handler, *args, **kwargs)
        return handler

    async def _lifespan(self, scope, receive, send):
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    if self._lifespan_factory is not None:
                        self._lifespan_ctx = self._lifespan_factory(self)
                        await self._lifespan_ctx.__aenter__()
                    for handler in self._startup_handlers:
                        result = handler()
                        if inspect.isawaitable(result):
                            await result
                except Exception:
                    logger.exception("Lifespan startup failed")
                    await send({"type": "lifespan.startup.failed"})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                try:
                    for handler in reversed(self._shutdown_handlers):
                        result = handler()
                        if inspect.isawaitable(result):
                            await result
                    if self._lifespan_ctx is not None:
                        await self._lifespan_ctx.__aexit__(None, None, None)
                        self._lifespan_ctx = None
                except Exception:
                    logger.exception("Lifespan shutdown failed")
                    await send({"type": "lifespan.shutdown.failed"})
                    return
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self._lifespan(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await self._websocket_handler(scope, receive, send)
            return
        if scope["type"] != "http":
            return

        req = Request(scope, receive, self)
        scope["jsweb.request"] = req

        csrf_token = req.cookies.get("csrf_token")
        req.new_csrf_token_generated = False
        if not csrf_token:
            csrf_token = secrets.token_hex(32)
            req.new_csrf_token_generated = True
        req.csrf_token = csrf_token
        if hasattr(self.config, "SECRET_KEY"):
            from ..authn.security_deps import SESSION_COOKIE_NAME, decode_session

            req.session = (
                decode_session(
                    req.cookies.get(SESSION_COOKIE_NAME), self.config.SECRET_KEY
                )
                or {}
            )
            scope["jsweb.session_original"] = dict(req.session)
            if "session" in req.cookies:
                req.user = get_current_user(req)

        if self._middleware_stack is None:
            self._middleware_stack = self._build_middleware_stack()
        await self._middleware_stack(scope, receive, send)

    # -- OpenAPI / automatic docs -----------------------------------------
    # Docs are ordinary static routes registered at construction, so the
    # request hot path is unchanged (one dict lookup, no docs branch).
    # The schema itself is built lazily on first docs access and cached
    # against the router generation: adding/removing any route (incl.
    # blueprints) invalidates it, nothing is built at startup.
    def _register_docs_routes(self):
        for kind, url in (
            ("openapi", self.openapi_url),
            ("docs", self.docs_url),
            ("redoc", self.redoc_url),
            ("rapidoc", self.rapidoc_url),
        ):
            endpoint = _DOCS_ENDPOINTS[kind]
            self.router.remove_route(endpoint)
            if not url:
                continue
            if kind == "openapi":
                handler = self._openapi_json_handler
            else:
                handler = self._make_docs_ui_handler(kind)
            self.router.add_route(
                url,
                handler,
                ["GET"],
                endpoint=endpoint,
                include_in_schema=False,
            )

    def _make_docs_ui_handler(self, kind):
        async def handler(req):
            return HTMLResponse(self._docs_html(kind))

        handler.__name__ = f"jsweb_{kind}_ui"
        return handler

    def _docs_html(self, kind):
        spec_url = self.openapi_url or "/openapi.json"
        key = (kind, spec_url, self.title)
        cached = self._docs_html_cache.get(key)
        if cached is not None:
            return cached
        title = _html.escape(str(self.title), quote=True)
        spec = _html.escape(spec_url, quote=True)
        if kind == "docs":
            page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} - Swagger UI</title>
<link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5.10.0/swagger-ui.css">
<style>body{{margin:0;padding:0}}.topbar{{display:none}}</style></head>
<body><div id="swagger-ui"></div>
<script src="https://unpkg.com/swagger-ui-dist@5.10.0/swagger-ui-bundle.js"></script>
<script src="https://unpkg.com/swagger-ui-dist@5.10.0/swagger-ui-standalone-preset.js"></script>
<script>window.onload=function(){{window.ui=SwaggerUIBundle({{url:'{spec}',dom_id:'#swagger-ui',deepLinking:true,presets:[SwaggerUIBundle.presets.apis,SwaggerUIStandalonePreset],plugins:[SwaggerUIBundle.plugins.DownloadUrl],layout:"StandaloneLayout",persistAuthorization:true,displayRequestDuration:true,filter:true,tryItOutEnabled:true}});}};</script>
</body></html>"""
        elif kind == "redoc":
            page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} - ReDoc</title><style>body{{margin:0;padding:0}}</style></head>
<body><redoc spec-url='{spec}' hide-hostname="true" expand-responses="200,201" path-in-middle-panel="true" native-scrollbars="true"></redoc>
<script src="https://cdn.redoc.ly/redoc/latest/bundles/redoc.standalone.js"></script>
</body></html>"""
        else:  # rapidoc
            page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} - RapiDoc</title>
<script type="module" src="https://unpkg.com/rapidoc/dist/rapidoc-min.js"></script></head>
<body><rapi-doc spec-url="{spec}" theme="dark" show-header="false" allow-try="true" allow-server-selection="false" allow-authentication="true" render-style="view" schema-style="table" default-schema-tab="model"></rapi-doc>
</body></html>"""
        self._docs_html_cache[key] = page
        return page

    def _openapi_cache_key(self):
        return (
            self.router.generation,
            self.title,
            self.version,
            self.description,
            self._legacy_docs,
        )

    def openapi(self):
        """OpenAPI 3.0 spec, built lazily and cached until routes change.

        Signature-driven from compiled handler plans; after
        ``setup_openapi_docs()`` the legacy decorator registry is merged
        in as before. The returned dict is the cached instance — treat
        it as read-only.
        """
        key = self._openapi_cache_key()
        if self._openapi_cache is not None and self._openapi_cache[0] == key:
            return self._openapi_cache[1]
        from ..docs.openapi import build_openapi

        spec = build_openapi(
            self, title=self.title, version=self.version, description=self.description
        )
        if self._legacy_docs:
            from ..docs.ui_handlers import get_builder

            legacy = get_builder().build()
            docs_urls = {
                u
                for u in (
                    self.docs_url,
                    self.redoc_url,
                    self.rapidoc_url,
                    self.openapi_url,
                )
                if u
            }
            paths = {
                p: item
                for p, item in legacy.get("paths", {}).items()
                if p not in docs_urls
            }
            for path, item in spec["paths"].items():
                merged = dict(paths.get(path, {}))
                merged.update(item)
                paths[path] = merged
            spec["paths"] = paths
            components = dict(legacy.get("components", {}))
            for comp_key, value in spec.get("components", {}).items():
                merged_c = dict(components.get(comp_key, {}))
                merged_c.update(value)
                components[comp_key] = merged_c
            if components:
                spec["components"] = components
        from .response import _dumps_json

        self._openapi_cache = (key, spec, _dumps_json(spec))
        return spec

    async def _openapi_json_handler(self, req):
        self.openapi()  # populate cache if stale
        return Response(self._openapi_cache[2], content_type="application/json")
