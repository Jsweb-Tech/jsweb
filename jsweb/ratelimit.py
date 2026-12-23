"""In-memory rate limiting (Phase 5): middleware + handler decorator.

Sliding-window limiter: each key keeps the timestamps of its recent
requests; a request is allowed while fewer than ``requests``
timestamps fall inside the trailing ``window`` seconds.

    app.add_middleware(RateLimitMiddleware, requests=100, window=60)

    @app.get("/search")
    @rate_limit(requests=10, window=60)
    async def search(req):
        ...

Responses (allowed and rejected) carry ``X-RateLimit-Limit``,
``X-RateLimit-Remaining`` and ``X-RateLimit-Reset`` (epoch seconds).
Rejections are ``429`` with a JSON ``{"detail": "Too Many Requests"}``
body and a ``Retry-After`` header (seconds, rounded up).

.. warning::
    State is per-process.  With N workers the effective limit is
    N x ``requests`` per window, and limits reset on restart.  For a
    strict global limit put the limiter in a shared store (e.g.
    Redis) or at the reverse proxy; this module intentionally has no
    dependencies.

Keys default to the client IP from the ASGI scope.  Behind a proxy
that is the proxy's IP, so pass ``key_func`` (e.g. reading a trusted
``X-Forwarded-For`` or an API-key header) in that deployment.
"""

from __future__ import annotations

import functools
import inspect
import json
import math
import threading
import time
from collections import deque

from .cache import _find_request
from .params import HTTPException

__all__ = ["RateLimitMiddleware", "rate_limit"]


class _SlidingWindowLimiter:
    """Thread-safe sliding-window counter keyed by string."""

    _SWEEP_AT = 4096  # tracked keys before expired buckets are swept

    def __init__(self, requests, window):
        if requests < 1:
            raise ValueError("requests must be >= 1")
        if window <= 0:
            raise ValueError("window must be > 0 seconds")
        self.requests = requests
        self.window = float(window)
        self._hits = {}  # key -> deque[monotonic timestamps]
        self._lock = threading.Lock()

    def check(self, key):
        """Record an attempt; return (allowed, remaining, reset, retry).

        ``reset`` is epoch seconds when the oldest hit leaves the
        window; ``retry`` is seconds to wait before retrying (0 when
        allowed).
        """
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            if len(self._hits) > self._SWEEP_AT:
                self._sweep(cutoff)
            hits = self._hits.get(key)
            if hits is None:
                hits = self._hits[key] = deque()
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) < self.requests:
                hits.append(now)
                allowed = True
                retry = 0
            else:
                allowed = False
                retry = max(1, math.ceil(hits[0] + self.window - now))
            remaining = max(0, self.requests - len(hits))
            reset_in = (hits[0] + self.window - now) if hits else self.window
            reset = int(time.time() + max(0.0, reset_in))
            return allowed, remaining, reset, retry

    def _sweep(self, cutoff):
        stale = [
            key for key, hits in self._hits.items()
            if not hits or hits[-1] <= cutoff
        ]
        for key in stale:
            del self._hits[key]

    def reset(self):
        """Forget every recorded hit."""
        with self._lock:
            self._hits.clear()


def _rate_headers(limit, remaining, reset, retry=0):
    headers = {
        "x-ratelimit-limit": str(limit),
        "x-ratelimit-remaining": str(remaining),
        "x-ratelimit-reset": str(reset),
    }
    if retry:
        headers["retry-after"] = str(retry)
    return headers


class RateLimitMiddleware:
    """ASGI middleware limiting requests per key (default: client IP).

    Args:
        app: The ASGI application to wrap.
        requests: Allowed requests per window.
        window: Window length in seconds.
        key_func: Optional ``key_func(scope) -> str`` (sync or async)
            overriding the client-IP key, e.g. per API key / user.
    """

    def __init__(self, app, requests=100, window=60, key_func=None):
        self.app = app
        self.requests = requests
        self.window = window
        self.key_func = key_func
        self.limiter = _SlidingWindowLimiter(requests, window)

    def reset(self):
        """Forget every recorded hit (tests, admin endpoints)."""
        self.limiter.reset()

    async def _key(self, scope):
        if self.key_func is not None:
            key = self.key_func(scope)
            if inspect.isawaitable(key):
                key = await key
            return str(key)
        client = scope.get("client") or ("unknown", 0)
        return str(client[0])

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        allowed, remaining, reset, retry = self.limiter.check(
            await self._key(scope)
        )
        headers = _rate_headers(self.requests, remaining, reset, retry)

        if not allowed:
            body = json.dumps({"detail": "Too Many Requests"}).encode()
            raw = [(b"content-type", b"application/json"),
                   (b"content-length", str(len(body)).encode())]
            raw += [(k.encode(), v.encode()) for k, v in headers.items()]
            await send({"type": "http.response.start", "status": 429,
                        "headers": raw})
            await send({"type": "http.response.body", "body": body})
            return

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                existing = {
                    k.decode().lower() for k, _ in message.get("headers", [])
                }
                extra = [
                    (k.encode(), v.encode())
                    for k, v in headers.items()
                    if k not in existing
                ]
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + extra
            await send(message)

        await self.app(scope, receive, send_wrapper)


def rate_limit(requests=100, window=60, key_func=None):
    """Limit calls to one handler/function; excess calls raise 429.

    The key is the client IP taken from the Request-like argument
    (positional or keyword) when the handler receives one; handlers
    without a request share a single bucket for that function.
    ``key_func(req)`` may override the key -- it receives the
    Request-like object, or ``None`` when there is none (note: unlike
    :class:`RateLimitMiddleware`'s ``key_func``, which receives the
    ASGI scope).

    On excess, raises ``HTTPException(429, "Too Many Requests")``
    carrying ``Retry-After`` and ``X-RateLimit-*`` headers, which the
    app renders as the standard JSON error body.  Works on sync and
    async callables, preserving signature/annotations so it can sit
    under ``@app.get(...)``.  The wrapper exposes ``.limiter``.
    """
    if callable(requests):  # bare @rate_limit without parentheses
        func, requests = requests, 100
        return rate_limit(requests, window, key_func)(func)

    def decorator(func):
        limiter = _SlidingWindowLimiter(requests, window)

        def key_for(args, kwargs):
            req = _find_request(args, kwargs)
            if key_func is not None:
                return str(key_func(req))
            if req is not None:
                client = (getattr(req, "scope", None) or {}).get("client")
                if client:
                    return str(client[0])
            return "global"

        def guard(args, kwargs):
            allowed, remaining, reset, retry = limiter.check(
                key_for(args, kwargs)
            )
            if not allowed:
                raise HTTPException(
                    429,
                    "Too Many Requests",
                    headers=_rate_headers(requests, remaining, reset, retry),
                )

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def wrapper(*args, **kwargs):
                guard(args, kwargs)
                return await func(*args, **kwargs)
        else:
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                guard(args, kwargs)
                return func(*args, **kwargs)

        wrapper.limiter = limiter
        return wrapper

    return decorator
