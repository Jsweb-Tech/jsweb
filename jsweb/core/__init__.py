"""Core framework: application, routing, compiled handler plans, HTTP types."""

# Lazy exports (PEP 562): importing this package must not trigger the
# implementation modules, which cross-import each other.
import importlib as _importlib

__all__ = [
    "Blueprint",
    "Body",
    "Cookie",
    "Depends",
    "HTMLResponse",
    "HTTPException",
    "Header",
    "JSONResponse",
    "JsWebApp",
    "Path",
    "Query",
    "RedirectResponse",
    "Request",
    "Response",
    "Router",
    "UploadedFile",
]

_EXPORTS = {
    "JsWebApp": "app",
    "Blueprint": "blueprints",
    "Body": "params",
    "Cookie": "params",
    "Depends": "params",
    "Header": "params",
    "HTTPException": "params",
    "Path": "params",
    "Query": "params",
    "Request": "request",
    "UploadedFile": "request",
    "HTMLResponse": "response",
    "JSONResponse": "response",
    "RedirectResponse": "response",
    "Response": "response",
    "Router": "routing",
}


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_importlib.import_module(f".{module}", __name__), name)


def __dir__():
    return sorted(__all__)
