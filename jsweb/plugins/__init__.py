"""Cross-cutting plugins: middleware, cache, rate limiting, observability."""

# Lazy exports (PEP 562): importing this package must not trigger the
# implementation modules, which cross-import each other.
import importlib as _importlib

__all__ = [
    "CORSMiddleware",
    "ETagMiddleware",
    "GZipMiddleware",
    "MemoryCache",
    "RateLimitMiddleware",
    "RedisCache",
    "RequestIDMiddleware",
    "TrustedHostMiddleware",
    "add_health_route",
    "cache",
    "healthz",
    "rate_limit",
]

_EXPORTS = {
    "ETagMiddleware": "cache",
    "MemoryCache": "cache",
    "RedisCache": "cache",
    "cache": "cache",
    "CORSMiddleware": "middleware",
    "GZipMiddleware": "middleware",
    "TrustedHostMiddleware": "middleware",
    "RequestIDMiddleware": "observability",
    "add_health_route": "observability",
    "healthz": "observability",
    "RateLimitMiddleware": "ratelimit",
    "rate_limit": "ratelimit",
}


def __getattr__(name):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_importlib.import_module(f".{module}", __name__), name)


def __dir__():
    return sorted(__all__)
