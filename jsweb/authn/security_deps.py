"""FastAPI-style security dependencies, JWT helpers and signed sessions.

Security schemes are *callable dependency objects*.  They work with the
existing plan system today, with no ``app.py``/``plan.py`` changes::

    from jsweb.core.params import Depends, HTTPException
    from jsweb.authn.security_deps import HTTPBearer, Security, decode_token

    bearer = HTTPBearer()

    @app.get("/me")
    async def me(creds=Depends(bearer)):
        payload = decode_token(creds.credentials, SECRET)
        return {"user": payload["sub"]}

How they plug into :mod:`jsweb.plan`: a dependency callable is compiled
from its signature, and a first parameter named ``request`` (or annotated
``Request``) receives the current request.  Every scheme therefore defines
a synchronous ``__call__(self, request)``; the plan runs sync dependencies
in the threadpool and an :class:`~jsweb.params.HTTPException` raised here
becomes the error response.  The request object is duck-typed -- anything
with ``headers``/``query``/``cookies`` dicts works, including
:class:`jsweb.websockets.WebSocket`, so the same schemes can guard a
websocket handshake.

Error behaviour (FastAPI parity, ``auto_error=True`` by default):

===================  =====  ==========================================
Scheme               Code   ``WWW-Authenticate``
===================  =====  ==========================================
``HTTPBasic``        401    ``Basic`` (plus ``realm="..."`` if set)
``HTTPBearer``       403    ``Bearer``
``OAuth2PasswordBearer`` 401 ``Bearer``
``APIKeyHeader/Query/Cookie`` 403  -- (no standard challenge)
===================  =====  ==========================================

With ``auto_error=False`` a missing/invalid credential returns ``None``
instead of raising, so the handler can implement optional auth.

Scopes: ``Security(dependency, scopes=[...])`` is a :class:`Depends`
subclass, so ``user = Security(get_user, scopes=["read"])`` and
``Annotated[User, Security(get_user, scopes=["read"])]`` both work in the
current plan compiler.  If the dependency declares a ``security_scopes``
parameter (or one annotated :class:`SecurityScopes`), it receives a
:class:`SecurityScopes` holding the required scopes and is responsible for
enforcing them (typically: decode the token, check its ``scope`` claim,
raise ``HTTPException(403)``).  The scopes are also recorded for OpenAPI
via :func:`collect_openapi_security`.

Implementation note: because ``plan.py`` cannot yet inject
``security_scopes`` itself, :class:`Security` wraps the dependency in a
small resolver that reuses the plan machinery for the dependency's own
parameters (``Request``, ``Depends(...)`` sub-dependencies, typed params)
and adds ``security_scopes``.  Yield-dependency teardown collected during
that resolution is stashed on ``request._security_cleanups``; ``app.py``
should drain it with :func:`run_security_cleanups` in its ``finally``
block (see the Phase 4 integration notes).  Moving scope injection into
``plan.py`` later would let ``Security`` become a plain marker -- do not
do both, or scopes would be injected twice.

JWT: :func:`create_access_token` / :func:`decode_token` are stdlib-only
HS256 (``hmac``/``hashlib``/``base64``), constant-time signature compare,
``exp``/``iat`` claims, and algorithm-confusion proof: only ``HS256`` is
ever accepted, whatever the token header or the ``algorithms`` argument
claims.  :func:`decode_token` raises :class:`JWTError`, which subclasses
``HTTPException`` with status 401, so raising it inside a dependency
directly produces a 401 response while ``except JWTError`` still works in
plain code.

Sessions: :func:`encode_session` / :func:`decode_session` implement a
signed (not encrypted!) cookie value with stdlib HMAC-SHA256.  Anyone can
read the payload; never store secrets in it.  ``app.py`` wires it as
``request.session`` (integration notes in the Phase 4 report).
"""

# NOTE: no `from __future__ import annotations` in this module on purpose.
# plan.py cannot resolve type hints on a dependency *instance*
# (typing.get_type_hints raises for instances), so the `request: Request`
# annotation on each scheme's __call__ must be a real class at runtime,
# not a string, for the plan compiler to recognise request injection.
import asyncio
import base64
import binascii
import hashlib
import hmac
import inspect
import json
import re
import time
from dataclasses import dataclass
from datetime import timedelta

from ..core.params import Depends, HTTPException, RequestValidationError
from ..core.request import Request

__all__ = [
    "APIKeyCookie",
    "APIKeyHeader",
    "APIKeyQuery",
    "HTTPBasic",
    "HTTPBasicCredentials",
    "HTTPBearer",
    "HTTPAuthorizationCredentials",
    "JWTError",
    "OAuth2PasswordBearer",
    "SESSION_COOKIE_NAME",
    "Security",
    "SecurityScopes",
    "collect_openapi_security",
    "create_access_token",
    "decode_session",
    "decode_token",
    "encode_session",
    "run_security_cleanups",
]


# ---------------------------------------------------------------------------
# Credential value objects
# ---------------------------------------------------------------------------


@dataclass
class HTTPAuthorizationCredentials:
    """Returned by :class:`HTTPBearer`: ``scheme`` + raw ``credentials``."""

    scheme: str
    credentials: str

    @property
    def token(self) -> str:
        """Alias for ``credentials`` (the bearer token)."""
        return self.credentials


@dataclass
class HTTPBasicCredentials:
    """Returned by :class:`HTTPBasic`."""

    username: str
    password: str


class SecurityScopes:
    """The scopes required by a ``Security(..., scopes=[...])`` use site.

    Injected into a dependency that declares a ``security_scopes``
    parameter.  ``security_scopes.scopes`` is the list of required scope
    strings; the dependency enforces them against the token.
    """

    __slots__ = ("scopes",)

    def __init__(self, scopes=None):
        self.scopes = list(scopes or [])

    def __iter__(self):
        return iter(self.scopes)

    def __contains__(self, scope):
        return scope in self.scopes

    def __len__(self):
        return len(self.scopes)

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"SecurityScopes({self.scopes!r})"

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type, handler):
        # plan.py builds a TypeAdapter for every annotated dependency
        # parameter; without this, `security_scopes: SecurityScopes`
        # would crash route registration instead of being injected.
        from pydantic_core import core_schema

        return core_schema.any_schema()


# ---------------------------------------------------------------------------
# Request duck-typing helpers
# ---------------------------------------------------------------------------


def _headers_of(request) -> dict:
    headers = getattr(request, "headers", None)
    if isinstance(headers, dict):
        return headers
    if isinstance(request, dict):  # raw ASGI scope
        return {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in request.get("headers", [])
        }
    return {}


def _header(request, name: str):
    headers = _headers_of(request)
    value = headers.get(name)
    if value is None:
        value = headers.get(name.lower())
    if value is None:  # last resort: case-insensitive scan
        lowered = name.lower()
        for key, val in headers.items():
            if key.lower() == lowered:
                return val
    return value


def _query_value(request, name: str):
    query = getattr(request, "query", None)
    if not isinstance(query, dict):
        query = getattr(request, "query_params", None)
    if isinstance(query, dict) and name in query:
        return query[name]
    multi = getattr(request, "query_multi", None)
    if isinstance(multi, dict):
        values = multi.get(name)
        if values:
            return values[0]
    return None


def _cookie_value(request, name: str):
    cookies = getattr(request, "cookies", None)
    if isinstance(cookies, dict):
        return cookies.get(name)
    return None


def _authorization(request):
    """Return ``(scheme, credentials)`` or ``(None, None)``."""
    raw = _header(request, "authorization")
    if not raw:
        return None, None
    parts = raw.strip().split(None, 1)
    if len(parts) != 2 or not parts[1].strip():
        return parts[0].lower(), None
    return parts[0].lower(), parts[1].strip()


# ---------------------------------------------------------------------------
# Security schemes
# ---------------------------------------------------------------------------


class _SecurityBase:
    """Common scheme plumbing: name, description, OpenAPI, auto_error."""

    # Cheap header parsing: plan.py runs these inline, no threadpool hop.
    _jsweb_inline = True

    def __init__(self, *, auto_error=True, scheme_name=None, description=None):
        self.auto_error = auto_error
        self.scheme_name = scheme_name or type(self).__name__
        self.description = description

    def openapi_scheme(self) -> dict:  # pragma: no cover - overridden
        raise NotImplementedError

    def _fail(self, status_code, detail, headers=None):
        if not self.auto_error:
            return None
        raise HTTPException(status_code, detail, headers=headers or {})

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} scheme_name={self.scheme_name!r}>"


class HTTPBasic(_SecurityBase):
    """``Authorization: Basic base64(user:password)``.

    Returns :class:`HTTPBasicCredentials`.  Missing/malformed credentials
    raise 401 with a ``WWW-Authenticate: Basic`` challenge (``realm``
    included when set).
    """

    def __init__(
        self, *, realm=None, auto_error=True, scheme_name=None, description=None
    ):
        super().__init__(
            auto_error=auto_error, scheme_name=scheme_name, description=description
        )
        self.realm = realm

    def openapi_scheme(self) -> dict:
        scheme = {"type": "http", "scheme": "basic"}
        if self.description:
            scheme["description"] = self.description
        return scheme

    def __call__(self, request: Request):
        scheme, credentials = _authorization(request)
        challenge = "Basic"
        if self.realm:
            challenge = f'Basic realm="{self.realm}"'
        headers = {"WWW-Authenticate": challenge}
        if scheme != "basic" or not credentials:
            return self._fail(401, "Not authenticated", headers)
        try:
            decoded = base64.b64decode(credentials, validate=True).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            return self._fail(401, "Invalid authentication credentials", headers)
        username, sep, password = decoded.partition(":")
        if not sep:
            return self._fail(401, "Invalid authentication credentials", headers)
        return HTTPBasicCredentials(username=username, password=password)


class HTTPBearer(_SecurityBase):
    """``Authorization: Bearer <token>``.

    Returns :class:`HTTPAuthorizationCredentials`.  Missing credentials or
    a non-Bearer scheme raise 403 (FastAPI parity) with a
    ``WWW-Authenticate: Bearer`` header.  ``bearerFormat`` is documentation
    only (e.g. ``"JWT"``) and appears in the OpenAPI scheme.
    """

    def __init__(
        self, *, bearerFormat=None, auto_error=True, scheme_name=None, description=None
    ):
        super().__init__(
            auto_error=auto_error, scheme_name=scheme_name, description=description
        )
        self.bearer_format = bearerFormat

    def openapi_scheme(self) -> dict:
        scheme = {"type": "http", "scheme": "bearer"}
        if self.bearer_format:
            scheme["bearerFormat"] = self.bearer_format
        if self.description:
            scheme["description"] = self.description
        return scheme

    def __call__(self, request: Request):
        scheme, credentials = _authorization(request)
        if scheme != "bearer" or not credentials:
            return self._fail(403, "Not authenticated", {"WWW-Authenticate": "Bearer"})
        return HTTPAuthorizationCredentials(scheme="Bearer", credentials=credentials)


class _APIKeyBase(_SecurityBase):
    location = "header"  # header | query | cookie

    def __init__(self, *, name, auto_error=True, scheme_name=None, description=None):
        super().__init__(
            auto_error=auto_error, scheme_name=scheme_name, description=description
        )
        self.name = name

    def openapi_scheme(self) -> dict:
        scheme = {"type": "apiKey", "in": self.location, "name": self.name}
        if self.description:
            scheme["description"] = self.description
        return scheme

    def _extract(self, request):  # pragma: no cover - overridden
        raise NotImplementedError

    def __call__(self, request: Request):
        value = self._extract(request)
        if not value:
            return self._fail(403, "Not authenticated")
        return value


class APIKeyHeader(_APIKeyBase):
    """API key in a header (default ``X-API-Key``); returns the key string."""

    location = "header"

    def __init__(
        self, name="X-API-Key", *, auto_error=True, scheme_name=None, description=None
    ):
        super().__init__(
            name=name,
            auto_error=auto_error,
            scheme_name=scheme_name,
            description=description,
        )

    def _extract(self, request):
        return _header(request, self.name)


class APIKeyQuery(_APIKeyBase):
    """API key in a query parameter (default ``api_key``)."""

    location = "query"

    def __init__(
        self, name="api_key", *, auto_error=True, scheme_name=None, description=None
    ):
        super().__init__(
            name=name,
            auto_error=auto_error,
            scheme_name=scheme_name,
            description=description,
        )

    def _extract(self, request):
        return _query_value(request, self.name)


class APIKeyCookie(_APIKeyBase):
    """API key in a cookie (default ``api_key``)."""

    location = "cookie"

    def __init__(
        self, name="api_key", *, auto_error=True, scheme_name=None, description=None
    ):
        super().__init__(
            name=name,
            auto_error=auto_error,
            scheme_name=scheme_name,
            description=description,
        )

    def _extract(self, request):
        return _cookie_value(request, self.name)


class OAuth2PasswordBearer(_SecurityBase):
    """OAuth2 password flow bearer token.

    ``OAuth2PasswordBearer(tokenUrl="/token", scopes={"read": "..."})`` --
    ``tokenUrl`` is where clients obtain a token (documentation/OpenAPI;
    you implement that endpoint yourself, typically returning
    ``{"access_token": create_access_token(...), "token_type": "bearer"}``).
    ``scopes`` may be a ``{name: description}`` dict or a list of names.
    Returns the raw token string; missing/non-Bearer credentials raise
    401 with ``WWW-Authenticate: Bearer``.
    """

    def __init__(
        self,
        tokenUrl=None,
        *,
        token_url=None,
        scopes=None,
        refreshUrl=None,
        auto_error=True,
        scheme_name=None,
        description=None,
    ):
        super().__init__(
            auto_error=auto_error, scheme_name=scheme_name, description=description
        )
        url = tokenUrl if tokenUrl is not None else token_url
        if not url:
            raise TypeError(
                "OAuth2PasswordBearer requires tokenUrl, "
                "e.g. OAuth2PasswordBearer(tokenUrl='/token')"
            )
        self.token_url = url
        self.refresh_url = refreshUrl
        if scopes is None:
            self.scopes = {}
        elif isinstance(scopes, dict):
            self.scopes = dict(scopes)
        else:
            self.scopes = {name: "" for name in scopes}

    # FastAPI spelling, for code/docs that read it back.
    @property
    def tokenUrl(self):  # noqa: N802 - FastAPI parity
        return self.token_url

    def openapi_scheme(self) -> dict:
        flow = {"tokenUrl": self.token_url, "scopes": dict(self.scopes)}
        if self.refresh_url:
            flow["refreshUrl"] = self.refresh_url
        scheme = {"type": "oauth2", "flows": {"password": flow}}
        if self.description:
            scheme["description"] = self.description
        return scheme

    def __call__(self, request: Request):
        scheme, credentials = _authorization(request)
        if scheme != "bearer" or not credentials:
            return self._fail(401, "Not authenticated", {"WWW-Authenticate": "Bearer"})
        return credentials


# ---------------------------------------------------------------------------
# Security() marker with scopes
# ---------------------------------------------------------------------------


def _accepts_security_scopes(dependency) -> bool:
    try:
        sig = inspect.signature(dependency)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if param.name == "security_scopes":
            return True
        if param.annotation is SecurityScopes:
            return True
        # `from __future__ import annotations` in user code makes the
        # annotation a string.
        if isinstance(param.annotation, str) and (
            param.annotation == "SecurityScopes"
            or param.annotation.endswith(".SecurityScopes")
        ):
            return True
    return False


def _is_security_scopes_param(name, annotation) -> bool:
    if name == "security_scopes" or annotation is SecurityScopes:
        return True
    return isinstance(annotation, str) and (
        annotation == "SecurityScopes" or annotation.endswith(".SecurityScopes")
    )


def _run_coro_sync(coro):
    """Run a coroutine to completion from synchronous dependency code.

    The plan runs sync dependencies in a threadpool thread (no running
    loop), so ``asyncio.run`` is the fast path.  If user code calls a
    ``Security`` dependency directly from async code, fall back to a
    helper thread so we never deadlock the running loop.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import threading

    box = {}

    def runner():
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # propagate faithfully
            box["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


class _SecurityDependency:
    """Resolver wrapper created by :class:`Security`.

    Behaves like the wrapped dependency, plus ``security_scopes``
    injection.  Exposes ``.dependency``/``.scopes`` so OpenAPI collection
    (and a future plan-level implementation) can see through it.
    """

    def __init__(self, dependency, scopes):
        self.dependency = dependency
        self.scopes = list(scopes or [])

    async def __call__(self, request: Request):
        return await self._resolve(request)

    async def _resolve(self, request):
        from ..core.plan import HandlerPlan, _build_kwargs, compile_dependency

        dependency = self.dependency
        # Honour app.dependency_overrides for the wrapped callable, the
        # same way plan._resolve_dependency does for plain Depends().
        app = getattr(request, "app", None)
        overrides = getattr(app, "dependency_overrides", None) if app else None
        if overrides and dependency in overrides:
            dependency = overrides[dependency]

        # Fast path: a bare scheme (the common Security(oauth) case) is
        # just header parsing — skip plan compilation/kwargs entirely.
        if isinstance(dependency, _SecurityBase) and not self.scopes:
            return dependency(request)

        scope = getattr(request, "scope", None) or {}
        path_params = dict(scope.get("path_params") or {})
        compiled = compile_dependency(dependency, frozenset(path_params))

        # Copy the compiled plan minus the security_scopes extractor
        # (plan.py would otherwise treat it as a required query param);
        # we inject it ourselves below.  The cached plan is not mutated.
        plan = HandlerPlan(dependency)
        for slot in HandlerPlan.__slots__:
            setattr(plan, slot, getattr(compiled.plan, slot))
        plan.extractors = tuple(
            ext
            for ext in compiled.plan.extractors
            if not _is_security_scopes_param(ext.name, ext.annotation)
        )

        cache: dict = {}
        cleanups: list = []
        errors: list = []
        kwargs = await _build_kwargs(
            plan, request, path_params, cache, cleanups, errors
        )
        if cleanups:
            # Yield-dependency teardown must run after the response;
            # app.py drains this list (run_security_cleanups).
            stash = getattr(request, "_security_cleanups", None)
            if stash is None:
                stash = request._security_cleanups = []
            stash.extend(cleanups)
        if errors:
            raise RequestValidationError(errors)
        if _accepts_security_scopes(dependency):
            # Find the declared parameter name (usually security_scopes).
            name = "security_scopes"
            for param in inspect.signature(dependency).parameters.values():
                if _is_security_scopes_param(param.name, param.annotation):
                    name = param.name
                    break
            kwargs[name] = SecurityScopes(self.scopes)

        if compiled.is_async_gen:
            agen = dependency(**kwargs)
            value = await agen.__anext__()
            stash = getattr(request, "_security_cleanups", None)
            if stash is None:
                stash = request._security_cleanups = []
            stash.append(agen)
            return value
        if compiled.is_gen:
            gen = dependency(**kwargs)
            value = next(gen)
            stash = getattr(request, "_security_cleanups", None)
            if stash is None:
                stash = request._security_cleanups = []
            stash.append(gen)
            return value
        if compiled.is_async:
            return await dependency(**kwargs)
        if getattr(dependency, "_jsweb_inline", False) or getattr(
            type(dependency), "_jsweb_inline", False
        ):
            return dependency(**kwargs)
        # Keep sync user code in the threadpool like plan.py does.
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: dependency(**kwargs))


async def run_security_cleanups(request) -> None:
    """Drain yield-dependency teardowns stashed by :class:`Security`.

    ``app.py`` integration: call this in the ``finally`` block of
    ``_asgi_app_handler`` (after the response is sent, or in the same
    finally that drains app-dependency cleanups).  Safe to call when
    nothing was stashed.
    """
    cleanups = getattr(request, "_security_cleanups", None)
    if not cleanups:
        return
    request._security_cleanups = []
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


class Security(Depends):
    """``Depends`` + required OAuth2 scopes.

    ``user = Security(get_current_user, scopes=["items:read"])`` where
    ``get_current_user(security_scopes, token=Depends(oauth2_scheme))``
    enforces ``security_scopes.scopes`` against the token.  Subclassing
    :class:`Depends` means the current plan compiler, ``Annotated[...]``
    metadata handling and route/app dependency lists all accept it
    unchanged; ``.scopes`` and ``.dependency`` (the original callable)
    are kept for OpenAPI collection.
    """

    __slots__ = ("scopes", "original_dependency")

    def __init__(self, dependency, *, scopes=None, use_cache=True):
        if dependency is None:
            raise TypeError("Security() requires a dependency callable")
        self.scopes = list(scopes or [])
        self.original_dependency = dependency
        super().__init__(
            _SecurityDependency(dependency, self.scopes),
            use_cache=use_cache,
        )

    def __repr__(self):  # pragma: no cover - debugging aid
        name = getattr(
            self.original_dependency, "__name__", repr(self.original_dependency)
        )
        return f"Security({name}, scopes={self.scopes!r})"


def collect_openapi_security(plan):
    """Collect OpenAPI security schemes + requirements from a handler plan.

    Returns ``(schemes, requirements)`` where ``schemes`` is the dict for
    ``components.securitySchemes`` and ``requirements`` is the operation's
    ``security`` list, e.g. ``[{"OAuth2PasswordBearer": ["read"]}]``.
    Walks nested dependencies, sees through :class:`Security` wrappers
    (attaching their scopes to the schemes found underneath), and
    disambiguates colliding ``scheme_name`` values with ``_2`` suffixes
    when the scheme definitions differ.

    ``docs/openapi.py`` integration, per operation::

        schemes, requirements = collect_openapi_security(route.plan)
        if schemes:
            components.setdefault("securitySchemes", {}).update(schemes)
        if requirements:
            operation["security"] = requirements
    """
    from ..core.plan import compile_dependency

    schemes: dict = {}
    assigned: dict = {}  # id(callable) -> assigned scheme name
    requirements: dict = {}  # assigned name -> [scopes, order-kept]

    def record(callable_obj, scopes):
        scheme = callable_obj.openapi_scheme()
        name = assigned.get(id(callable_obj))
        if name is None:
            base = getattr(callable_obj, "scheme_name", type(callable_obj).__name__)
            name = base
            suffix = 2
            while name in schemes and schemes[name] != scheme:
                name = f"{base}_{suffix}"
                suffix += 1
            schemes[name] = scheme
            assigned[id(callable_obj)] = name
        merged = requirements.setdefault(name, [])
        for scope in scopes:
            if scope not in merged:
                merged.append(scope)

    def walk(dependencies, scopes, seen):
        for dep in dependencies:
            callable_obj = dep.callable
            if isinstance(callable_obj, _SecurityDependency):
                inner = compile_dependency(callable_obj.dependency)
                walk(
                    inner.plan.dependencies,
                    list(scopes) + list(callable_obj.scopes),
                    seen,
                )
                if hasattr(callable_obj.dependency, "openapi_scheme"):
                    record(
                        callable_obj.dependency,
                        list(scopes) + list(callable_obj.scopes),
                    )
                continue
            if hasattr(callable_obj, "openapi_scheme") and hasattr(
                callable_obj, "scheme_name"
            ):
                record(callable_obj, scopes)
            sub = dep.plan.dependencies
            if sub and id(dep.plan) not in seen:
                walk(sub, scopes, seen | {id(dep.plan)})

    walk(getattr(plan, "dependencies", ()), [], frozenset())
    return schemes, [{name: scopes} for name, scopes in requirements.items()]


# ---------------------------------------------------------------------------
# JWT (HS256, stdlib only)
# ---------------------------------------------------------------------------


class JWTError(HTTPException):
    """Invalid/expired token.  An ``HTTPException`` with status 401, so
    raising it from a dependency returns a 401 response directly."""

    def __init__(self, detail="Could not validate credentials"):
        super().__init__(401, detail, headers={"WWW-Authenticate": "Bearer"})


_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not segment or not _B64URL_RE.match(segment) or len(segment) % 4 == 1:
        raise JWTError("Invalid token")
    padded = segment + "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError):
        raise JWTError("Invalid token") from None


def _secret_bytes(secret) -> bytes:
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    if not isinstance(secret, (bytes, bytearray)) or not secret:
        raise ValueError("secret must be a non-empty str or bytes")
    return bytes(secret)


def create_access_token(
    data: dict, secret, expires_minutes=30, algorithm="HS256", expires_delta=None
) -> str:
    """Create a signed HS256 JWT.

    ``data`` is copied (never mutated); ``iat`` is set to now and ``exp``
    to now + ``expires_minutes`` (or ``expires_delta``, a
    :class:`datetime.timedelta`, which takes precedence).  Pass
    ``expires_minutes=None`` for a token with no ``exp`` claim (an ``exp``
    already present in ``data`` is then kept).  Only ``HS256`` exists --
    any other ``algorithm`` raises :class:`ValueError`.
    """
    if algorithm != "HS256":
        raise ValueError(
            f"Unsupported JWT algorithm {algorithm!r}: only HS256 is supported"
        )
    if not isinstance(data, dict):
        raise TypeError("data must be a dict of claims")
    now = int(time.time())
    payload = dict(data)
    payload["iat"] = now
    if expires_delta is not None:
        if not isinstance(expires_delta, timedelta):
            raise TypeError("expires_delta must be a datetime.timedelta")
        payload["exp"] = now + int(expires_delta.total_seconds())
    elif expires_minutes is not None:
        payload["exp"] = now + int(expires_minutes * 60)
    header = {"alg": "HS256", "typ": "JWT"}
    signing_input = ".".join(
        [
            _b64url_encode(json.dumps(header, separators=(",", ":")).encode()),
            _b64url_encode(
                json.dumps(payload, separators=(",", ":"), default=str).encode()
            ),
        ]
    )
    signature = hmac.new(
        _secret_bytes(secret), signing_input.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{signing_input}.{_b64url_encode(signature)}"


def decode_token(token, secret, algorithms=("HS256",), leeway=0) -> dict:
    """Verify and decode an HS256 JWT, returning its claims dict.

    Raises :class:`JWTError` (HTTP 401) on a malformed token, a bad
    signature, an expired ``exp`` or a future ``nbf``.  Algorithm
    confusion is rejected outright: the header ``alg`` must be exactly
    ``HS256`` and listed in ``algorithms`` -- ``none``, ``RS256`` etc.
    are never accepted, even if a caller lists them.  ``leeway`` is in
    seconds and applies to ``exp``/``nbf`` clock-skew tolerance.
    """
    if isinstance(algorithms, str):
        algorithms = (algorithms,)
    if not isinstance(token, str):
        raise JWTError("Invalid token")
    parts = token.split(".")
    if len(parts) != 3:
        raise JWTError("Invalid token")
    header_segment, payload_segment, signature_segment = parts
    try:
        header = json.loads(_b64url_decode(header_segment))
    except (ValueError, UnicodeDecodeError):
        raise JWTError("Invalid token") from None
    if not isinstance(header, dict):
        raise JWTError("Invalid token")
    alg = header.get("alg")
    if alg != "HS256" or alg not in algorithms:
        raise JWTError("Invalid token algorithm")
    typ = header.get("typ")
    if typ is not None and str(typ).upper() != "JWT":
        raise JWTError("Invalid token")
    signature = _b64url_decode(signature_segment)
    expected = hmac.new(
        _secret_bytes(secret),
        f"{header_segment}.{payload_segment}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(signature, expected):
        raise JWTError("Invalid token signature")
    try:
        payload = json.loads(_b64url_decode(payload_segment))
    except (ValueError, UnicodeDecodeError):
        raise JWTError("Invalid token") from None
    if not isinstance(payload, dict):
        raise JWTError("Invalid token")
    now = time.time()
    exp = payload.get("exp")
    if exp is not None:
        if not isinstance(exp, (int, float)) or isinstance(exp, bool):
            raise JWTError("Invalid token")
        if now > exp + leeway:
            raise JWTError("Token has expired")
    nbf = payload.get("nbf")
    if nbf is not None:
        if not isinstance(nbf, (int, float)) or isinstance(nbf, bool):
            raise JWTError("Invalid token")
        if now + leeway < nbf:
            raise JWTError("Token is not yet valid")
    return payload


# ---------------------------------------------------------------------------
# Signed-cookie sessions (stdlib HMAC; signed, NOT encrypted)
# ---------------------------------------------------------------------------

SESSION_COOKIE_NAME = "jsweb_session"  # distinct from auth.py login cookie "session"
_SESSION_DOMAIN = b"jsweb-session:"


def encode_session(data: dict, secret) -> str:
    """Encode ``data`` as a signed cookie value.

    The payload is readable by anyone (base64 JSON) -- signing only
    prevents tampering.  Keep it small and secret-free (a user id, a
    theme, a cart id).  An ``iat`` timestamp is embedded so
    :func:`decode_session` can enforce ``max_age``.
    """
    if not isinstance(data, dict):
        raise TypeError("session data must be a dict")
    payload = {"d": data, "iat": int(time.time())}
    segment = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), default=str).encode()
    )
    signature = hmac.new(
        _secret_bytes(secret),
        _SESSION_DOMAIN + segment.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{segment}.{_b64url_encode(signature)}"


def decode_session(value, secret, max_age=None):
    """Decode a signed session cookie value.

    Returns the session dict, or ``None`` for a missing, malformed,
    tampered or (when ``max_age`` seconds is given) expired value.
    Never raises for bad cookie input; an empty ``secret`` is a
    configuration error and raises :class:`ValueError`.
    """
    key = _secret_bytes(secret)
    if not value or not isinstance(value, str):
        return None
    segment, dot, signature_segment = value.partition(".")
    if not dot or not segment or not signature_segment:
        return None
    try:
        signature = _b64url_decode(signature_segment)
    except JWTError:
        return None
    expected = hmac.new(
        key, _SESSION_DOMAIN + segment.encode("ascii"), hashlib.sha256
    ).digest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        payload = json.loads(_b64url_decode(segment))
    except (JWTError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("d"), dict):
        return None
    if max_age is not None:
        iat = payload.get("iat")
        if not isinstance(iat, (int, float)) or time.time() - iat > max_age:
            return None
    return payload["d"]
