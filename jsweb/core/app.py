import asyncio
import dataclasses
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
        title="JsWeb API",
        version="1.0.0",
        dependencies=None,
    ):
        self.router = Router()
        self.template_filters = {}
        self.config = config if config is not None else types.SimpleNamespace()
        self.title = title
        self.version = version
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
    def route(self, path, methods=None, endpoint=None, **options):
        return self.router.route(path, methods, endpoint, **options)

    def _method_route(self, method):
        def decorator(path, **options):
            return self.router.route(path, [method], **options)

        return decorator

    def get(self, path, **options):
        return self.router.route(path, ["GET"], **options)

    def post(self, path, **options):
        return self.router.route(path, ["POST"], **options)

    def put(self, path, **options):
        return self.router.route(path, ["PUT"], **options)

    def delete(self, path, **options):
        return self.router.route(path, ["DELETE"], **options)

    def patch(self, path, **options):
        return self.router.route(path, ["PATCH"], **options)

    def head(self, path, **options):
        return self.router.route(path, ["HEAD"], **options)

    def options(self, path, **options):
        return self.router.route(path, ["OPTIONS"], **options)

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

    # -- OpenAPI ----------------------------------------------------------
    def openapi(self):
        """Signature-driven OpenAPI 3.0 spec built from compiled plans."""
        from ..docs.openapi import build_openapi

        return build_openapi(self)
