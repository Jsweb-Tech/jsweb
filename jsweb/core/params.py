"""FastAPI-style parameter markers, dependencies and HTTP exceptions.

Everything in this module is a plain data holder: markers are read once,
at route registration, by the plan compiler in :mod:`jsweb.plan`.  Nothing
here runs per request.
"""

from __future__ import annotations

__all__ = [
    "Body",
    "Cookie",
    "Depends",
    "Header",
    "HTTPException",
    "Path",
    "Query",
    "RequestValidationError",
    "status",
]


class _Marker:
    """Base for Query/Header/Cookie/Path/Body parameter markers."""

    __slots__ = ("default", "alias", "description", "deprecated", "example")

    location = "query"

    def __init__(
        self,
        default=...,
        *,
        alias=None,
        description=None,
        deprecated=False,
        example=None,
    ):
        self.default = default
        self.alias = alias
        self.description = description
        self.deprecated = deprecated
        self.example = example


class Query(_Marker):
    location = "query"


class Header(_Marker):
    location = "header"


class Cookie(_Marker):
    location = "cookie"


class Path(_Marker):
    location = "path"


class Body(_Marker):
    location = "body"


class Depends:
    """Declare a dependency: ``db = Depends(get_db)`` or
    ``Annotated[Session, Depends(get_db)]``."""

    __slots__ = ("dependency", "use_cache")

    def __init__(self, dependency, *, use_cache=True):
        self.dependency = dependency
        self.use_cache = use_cache

    def __repr__(self):  # pragma: no cover - debugging aid
        name = getattr(self.dependency, "__name__", repr(self.dependency))
        return f"Depends({name})"


class HTTPException(Exception):
    """Raise from a handler/dependency to return an HTTP error response."""

    def __init__(self, status_code, detail=None, headers=None):
        self.status_code = status_code
        self.detail = detail
        self.headers = headers or {}
        super().__init__(detail)

    # FastAPI/Starlette compatibility alias
    @property
    def status(self):
        return self.status_code


class RequestValidationError(Exception):
    """422 validation failure; ``errors`` is FastAPI-shaped detail list."""

    status_code = 422

    def __init__(self, errors):
        self.errors = errors
        super().__init__(str(errors))

    def detail(self):
        return self.errors


class _Status:
    """``status.HTTP_201_CREATED`` style constants (generated)."""

    _CODES = {
        100: "CONTINUE",
        101: "SWITCHING_PROTOCOLS",
        102: "PROCESSING",
        200: "OK",
        201: "CREATED",
        202: "ACCEPTED",
        203: "NON_AUTHORITATIVE_INFORMATION",
        204: "NO_CONTENT",
        205: "RESET_CONTENT",
        206: "PARTIAL_CONTENT",
        207: "MULTI_STATUS",
        208: "ALREADY_REPORTED",
        226: "IM_USED",
        300: "MULTIPLE_CHOICES",
        301: "MOVED_PERMANENTLY",
        302: "FOUND",
        303: "SEE_OTHER",
        304: "NOT_MODIFIED",
        305: "USE_PROXY",
        307: "TEMPORARY_REDIRECT",
        308: "PERMANENT_REDIRECT",
        400: "BAD_REQUEST",
        401: "UNAUTHORIZED",
        402: "PAYMENT_REQUIRED",
        403: "FORBIDDEN",
        404: "NOT_FOUND",
        405: "METHOD_NOT_ALLOWED",
        406: "NOT_ACCEPTABLE",
        407: "PROXY_AUTHENTICATION_REQUIRED",
        408: "REQUEST_TIMEOUT",
        409: "CONFLICT",
        410: "GONE",
        411: "LENGTH_REQUIRED",
        412: "PRECONDITION_FAILED",
        413: "REQUEST_ENTITY_TOO_LARGE",
        414: "REQUEST_URI_TOO_LONG",
        415: "UNSUPPORTED_MEDIA_TYPE",
        416: "REQUESTED_RANGE_NOT_SATISFIABLE",
        417: "EXPECTATION_FAILED",
        418: "IM_A_TEAPOT",
        421: "MISDIRECTED_REQUEST",
        422: "UNPROCESSABLE_ENTITY",
        423: "LOCKED",
        424: "FAILED_DEPENDENCY",
        425: "TOO_EARLY",
        426: "UPGRADE_REQUIRED",
        428: "PRECONDITION_REQUIRED",
        429: "TOO_MANY_REQUESTS",
        431: "REQUEST_HEADER_FIELDS_TOO_LARGE",
        451: "UNAVAILABLE_FOR_LEGAL_REASONS",
        500: "INTERNAL_SERVER_ERROR",
        501: "NOT_IMPLEMENTED",
        502: "BAD_GATEWAY",
        503: "SERVICE_UNAVAILABLE",
        504: "GATEWAY_TIMEOUT",
        505: "HTTP_VERSION_NOT_SUPPORTED",
        507: "INSUFFICIENT_STORAGE",
        511: "NETWORK_AUTHENTICATION_REQUIRED",
    }

    def __init__(self):
        for code, name in self._CODES.items():
            setattr(self, f"HTTP_{code}_{name}", code)


status = _Status()
