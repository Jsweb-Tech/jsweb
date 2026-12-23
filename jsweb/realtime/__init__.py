"""Realtime: WebSockets, streaming responses, background tasks."""

# Lazy exports (PEP 562): importing this package must not trigger the
# implementation modules, which cross-import each other.
import importlib as _importlib

__all__ = [
    "BackgroundTask",
    "BackgroundTasks",
    "EventSourceResponse",
    "FileResponse",
    "StreamingResponse",
    "WebSocket",
    "WebSocketDisconnect",
]

_EXPORTS = {
    "BackgroundTask": "background",
    "BackgroundTasks": "background",
    "EventSourceResponse": "streaming",
    "FileResponse": "streaming",
    "StreamingResponse": "streaming",
    "WebSocket": "websockets",
    "WebSocketDisconnect": "websockets",
}


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_importlib.import_module(f".{module}", __name__), name)


def __dir__():
    return sorted(__all__)
