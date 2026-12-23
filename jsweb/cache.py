"""Response/function caching and ETag support (Phase 5).

Three layers, smallest first:

* :class:`MemoryCache` -- in-process LRU cache with per-entry TTL.
  Thread-safe and async-safe; no dependencies.  This is the default
  backend for the :func:`cache` decorator.
* :class:`RedisCache` -- the same async interface backed by Redis
  (``pip install "jsweb[cache]"``).  Use it when several workers must
  share one cache; values must be JSON-serialisable.
* :func:`cache` -- decorator for plain functions *and* route handlers::

      @app.get("/users/{uid}")
      @cache(ttl=60)
      async def user(req, uid: int):
          return {"id": uid}

  Dict/JSON-serialisable returns and ``Response`` returns (body,
  status and headers) are cached.  When a request object is among the
  arguments the key is ``method + path + query string``; otherwise it
  is built from the arguments.  Non-GET/HEAD requests are never
  cached (the body is not part of the key).

* :class:`ETagMiddleware` -- adds a strong ``ETag`` to GET responses
  and answers ``If-None-Match`` with ``304 Not Modified``.

TTL semantics (both backends): ``ttl=None`` means "use the backend's
``default_ttl``"; ``ttl <= 0`` (or a non-positive ``default_ttl``)
means the entry never expires.
"""

from __future__ import annotations

import base64
import copy
import functools
import hashlib
import inspect
import json
import logging
import threading
import time
from collections import OrderedDict
from urllib.parse import urlencode

from .response import Response

__all__ = [
    "MemoryCache",
    "RedisCache",
    "cache",
    "generate_etag",
    "ETagMiddleware",
    "etag_middleware",
]

logger = logging.getLogger(__name__)

_MISS = object()
_ENVELOPE = "__jsweb_cache__"


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

class MemoryCache:
    """In-process LRU cache with TTL expiry.

    Args:
        maxsize: Maximum number of entries; least-recently-used entries
            are evicted first.  ``None`` means unbounded.
        default_ttl: Seconds an entry lives when ``set`` is called
            without an explicit ``ttl``.  ``None``/``<= 0`` = forever.

    All methods are coroutines (same interface as :class:`RedisCache`)
    but the work itself is synchronous and guarded by a lock, so the
    cache is safe to share between threads and event loops.  Values
    are stored as-is (any Python object).
    """

    supports_sync = True

    def __init__(self, maxsize=1000, default_ttl=60):
        if maxsize is not None and maxsize < 1:
            raise ValueError("maxsize must be >= 1 or None (unbounded)")
        self.maxsize = maxsize
        self.default_ttl = default_ttl
        self._data = OrderedDict()  # key -> (value, expires_at | None)
        self._lock = threading.Lock()

    # -- synchronous core (also used by the sync decorator wrapper) --
    def _expiry(self, ttl):
        effective = self.default_ttl if ttl is None else ttl
        if effective is None or effective <= 0:
            return None
        return time.monotonic() + effective

    def _get_sync(self, key, default=None):
        with self._lock:
            entry = self._data.get(key, _MISS)
            if entry is _MISS:
                return default
            value, expires_at = entry
            if expires_at is not None and expires_at <= time.monotonic():
                del self._data[key]
                return default
            self._data.move_to_end(key)
            return value

    def _set_sync(self, key, value, ttl=None):
        with self._lock:
            self._data[key] = (value, self._expiry(ttl))
            self._data.move_to_end(key)
            if self.maxsize is not None:
                while len(self._data) > self.maxsize:
                    self._data.popitem(last=False)
            return True

    def _delete_sync(self, key):
        with self._lock:
            return self._data.pop(key, _MISS) is not _MISS

    def _clear_sync(self):
        with self._lock:
            self._data.clear()

    # -- async interface --
    async def get(self, key, default=None):
        """Return the cached value, or ``default`` on miss/expiry."""
        return self._get_sync(key, default)

    async def set(self, key, value, ttl=None):
        """Store ``value`` under ``key`` for ``ttl`` seconds."""
        return self._set_sync(key, value, ttl)

    async def delete(self, key):
        """Remove ``key``; return True if it existed."""
        return self._delete_sync(key)

    async def clear(self):
        """Drop every entry."""
        self._clear_sync()

    def __len__(self):
        with self._lock:
            return len(self._data)

    def __contains__(self, key):
        return self._get_sync(key, _MISS) is not _MISS


class RedisCache:
    """Redis-backed cache with the same async interface as MemoryCache.

    Requires the optional extra: ``pip install "jsweb[cache]"``.
    Values must be JSON-serialisable (they are stored as JSON text).

    Args:
        url: Redis connection URL.
        default_ttl: Seconds an entry lives when ``set`` is called
            without an explicit ``ttl``.  ``None``/``<= 0`` = forever.
        key_prefix: Prefix prepended to every key.  When set,
            :meth:`clear` deletes only prefixed keys; otherwise it
            flushes the whole database -- set a prefix on shared
            Redis instances.
        client: Pre-built ``redis.asyncio`` client (mainly for tests);
            skips the import and URL handling.
    """

    supports_sync = False

    def __init__(self, url="redis://localhost:6379/0", default_ttl=60,
                 key_prefix="", client=None):
        self.url = url
        self.default_ttl = default_ttl
        self.key_prefix = key_prefix
        if client is not None:
            self._client = client
            return
        try:
            import redis.asyncio as aioredis
        except ImportError:
            raise ImportError(
                "RedisCache requires the redis package. "
                'Install it with: pip install "jsweb[cache]"'
            ) from None
        self._client = aioredis.from_url(url, decode_responses=True)

    def _key(self, key):
        return f"{self.key_prefix}{key}"

    async def get(self, key, default=None):
        """Return the cached value, or ``default`` on miss/expiry."""
        raw = await self._client.get(self._key(key))
        if raw is None:
            return default
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            # Value written by something else; hand it back untouched.
            return raw

    async def set(self, key, value, ttl=None):
        """Store JSON-serialisable ``value`` under ``key``."""
        effective = self.default_ttl if ttl is None else ttl
        payload = json.dumps(value)
        if effective is None or effective <= 0:
            await self._client.set(self._key(key), payload)
        else:
            await self._client.set(
                self._key(key), payload, px=max(1, int(effective * 1000))
            )
        return True

    async def delete(self, key):
        """Remove ``key``; return True if it existed."""
        return bool(await self._client.delete(self._key(key)))

    async def clear(self):
        """Drop cached entries (prefixed keys only, if a prefix is set)."""
        if not self.key_prefix:
            await self._client.flushdb()
            return
        batch = []
        async for key in self._client.scan_iter(match=f"{self.key_prefix}*"):
            batch.append(key)
            if len(batch) >= 500:
                await self._client.delete(*batch)
                batch = []
        if batch:
            await self._client.delete(*batch)

    async def close(self):
        """Close the underlying Redis client."""
        aclose = getattr(self._client, "aclose", None)
        if aclose is not None:
            await aclose()
        else:  # older redis-py
            await self._client.close()


# ---------------------------------------------------------------------------
# @cache decorator
# ---------------------------------------------------------------------------

def _is_request_like(obj):
    return (
        obj is not None
        and not isinstance(obj, (dict, list, str, bytes))
        and hasattr(obj, "path")
        and (hasattr(obj, "method") or hasattr(obj, "scope"))
    )


def _find_request(args, kwargs):
    """Locate a Request-like argument (positional or keyword).

    Route handlers receive the request as a keyword argument from the
    plan dispatcher, plain calls usually pass it positionally; accept
    both.
    """
    if args and _is_request_like(args[0]):
        return args[0]
    for value in kwargs.values():
        if _is_request_like(value):
            return value
    return None


def _request_target(req):
    scope = getattr(req, "scope", None) or {}
    path = getattr(req, "path", None) or scope.get("path", "/")
    query_string = scope.get("query_string", b"")
    if isinstance(query_string, bytes):
        query = query_string.decode("utf-8", "replace")
    else:
        query = str(query_string or "")
    if not query:
        query_multi = getattr(req, "query_multi", None)
        if query_multi:
            query = urlencode(sorted(query_multi.items()), doseq=True)
        elif getattr(req, "query", None):
            query = urlencode(sorted(req.query.items()), doseq=True)
    method = (getattr(req, "method", None) or scope.get("method") or "GET")
    return method.upper(), path, query


def _stable_repr(value):
    try:
        return json.dumps(value, sort_keys=True, default=repr)
    except (TypeError, ValueError):
        return repr(value)


def _make_key(prefix, args, kwargs):
    req = _find_request(args, kwargs)
    if req is not None:
        method, path, query = _request_target(req)
        rest_args = args[1:] if args and args[0] is req else args
        rest_kwargs = {k: v for k, v in kwargs.items() if v is not req}
        key = f"{prefix}:{method}:{path}"
        if query:
            key += f"?{query}"
        if rest_args or rest_kwargs:
            digest = hashlib.sha256(
                _stable_repr((rest_args, rest_kwargs)).encode()
            ).hexdigest()
            key += f"#{digest}"
        return key
    digest = hashlib.sha256(
        _stable_repr((args, kwargs)).encode()
    ).hexdigest()
    return f"{prefix}:{digest}"


def _encode_result(result):
    """Wrap a return value for storage; None means "do not cache"."""
    if isinstance(result, Response):
        if result.status_code >= 400 or getattr(result, "_cookies", None):
            # Errors and Set-Cookie responses are per-request; never
            # replay them to another caller.
            return None
        body = result.body
        if isinstance(body, str):
            body = body.encode("utf-8")
        headers = {
            str(k).lower(): str(v)
            for k, v in result.headers.items()
            if str(k).lower() not in ("content-length", "set-cookie")
        }
        return {
            _ENVELOPE: 1,
            "kind": "response",
            "status": result.status_code,
            "headers": headers,
            "body": base64.b64encode(bytes(body)).decode("ascii"),
        }
    if isinstance(result, (bytes, bytearray)):
        return {
            _ENVELOPE: 1,
            "kind": "bytes",
            "body": base64.b64encode(bytes(result)).decode("ascii"),
        }
    try:
        json.dumps(result)
    except (TypeError, ValueError):
        logger.debug("cache: return value is not JSON-serialisable; "
                     "skipping cache")
        return None
    # Deep-copy so later mutation of the returned object cannot
    # poison the cached entry (matters for MemoryCache).
    return {_ENVELOPE: 1, "kind": "json", "data": copy.deepcopy(result)}


def _decode_result(envelope):
    kind = envelope.get("kind")
    if kind == "response":
        return Response(
            base64.b64decode(envelope["body"]),
            status_code=envelope["status"],
            headers=dict(envelope["headers"]),
        )
    if kind == "bytes":
        return base64.b64decode(envelope["body"])
    return copy.deepcopy(envelope.get("data"))


def _cacheable_call(args, kwargs):
    """Only GET/HEAD handler calls are cached; plain functions always."""
    req = _find_request(args, kwargs)
    if req is None:
        return True
    method, _, _ = _request_target(req)
    return method in ("GET", "HEAD")


def cache(ttl=60, key_prefix="", backend=None):
    """Cache a function's or route handler's return value.

    Args:
        ttl: Seconds entries live (``None`` = backend default,
            ``<= 0`` = forever).
        key_prefix: Key namespace.  Defaults to the function's
            ``module.qualname``.  Two functions sharing a prefix *and*
            a backend share entries for identical arguments.
        backend: A :class:`MemoryCache`/:class:`RedisCache` (or any
            object with async ``get``/``set``).  Defaults to a fresh
            :class:`MemoryCache` per decorated function; pass one
            shared backend to cache across functions/workers.

    Works on ``async def`` and plain ``def`` callables (the wrapper
    preserves sync/async-ness, signature and annotations, so it can
    sit under ``@app.get(...)``).  A sync function needs a backend
    with a synchronous core (MemoryCache); pairing one with
    RedisCache raises ``TypeError`` at decoration time -- make the
    handler ``async def`` instead.

    The wrapper exposes ``.backend`` (the store) for inspection or
    manual invalidation, e.g. ``await handler.backend.clear()``.
    """
    if callable(ttl):  # bare @cache without parentheses
        func, ttl = ttl, 60
        return cache(ttl=ttl, key_prefix=key_prefix, backend=backend)(func)

    def decorator(func):
        store = backend if backend is not None else MemoryCache()
        prefix = key_prefix or f"{func.__module__}.{func.__qualname__}"

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def wrapper(*args, **kwargs):
                if not _cacheable_call(args, kwargs):
                    return await func(*args, **kwargs)
                key = _make_key(prefix, args, kwargs)
                hit = await store.get(key, _MISS)
                if hit is not _MISS:
                    return _decode_result(hit)
                result = await func(*args, **kwargs)
                envelope = _encode_result(result)
                if envelope is not None:
                    await store.set(key, envelope, ttl=ttl)
                return result
        else:
            if not getattr(store, "supports_sync", False):
                raise TypeError(
                    "@cache on a synchronous function requires a backend "
                    "with a synchronous core (MemoryCache); "
                    f"{type(store).__name__} is async-only -- make the "
                    "function 'async def' or use MemoryCache."
                )

            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                if not _cacheable_call(args, kwargs):
                    return func(*args, **kwargs)
                key = _make_key(prefix, args, kwargs)
                hit = store._get_sync(key, _MISS)
                if hit is not _MISS:
                    return _decode_result(hit)
                result = func(*args, **kwargs)
                envelope = _encode_result(result)
                if envelope is not None:
                    store._set_sync(key, envelope, ttl=ttl)
                return result

        wrapper.backend = store
        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# ETag
# ---------------------------------------------------------------------------

def generate_etag(body):
    """Return a strong ETag (quoted SHA-256 hex) for ``body`` bytes."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    return '"' + hashlib.sha256(bytes(body)).hexdigest() + '"'


def _etag_matches(if_none_match, etag):
    """Weak comparison per RFC 9110: ``W/`` prefixes are ignored."""
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == etag:
            return True
    return False


class ETagMiddleware:
    """Add ``ETag`` to GET responses; answer ``If-None-Match`` with 304.

    Only successful (200) GET responses without an existing ``ETag``
    or ``Cache-Control: no-store`` are tagged (``Set-Cookie`` does not
    block tagging -- JsWeb sets a CSRF cookie on first visit -- and is
    preserved on 304 responses).  The
    response body is buffered to hash it (same trade-off as
    GZipMiddleware), so do not wrap streaming endpoints with it.

        app.add_middleware(ETagMiddleware)
    """

    _KEEP_ON_304 = {b"cache-control", b"content-location", b"date",
                    b"expires", b"vary", b"set-cookie"}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "GET":
            await self.app(scope, receive, send)
            return

        request_headers = {
            k.decode().lower(): v.decode()
            for k, v in scope.get("headers", [])
        }
        if_none_match = request_headers.get("if-none-match")

        start = None
        chunks = []

        async def send_wrapper(message):
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    await self._respond(send, start, b"".join(chunks),
                                        if_none_match)

        await self.app(scope, receive, send_wrapper)

    async def _respond(self, send, start, body, if_none_match):
        status = start["status"]
        headers = [(k.lower(), v) for k, v in start.get("headers", [])]
        header_map = dict(headers)
        etag = header_map.get(b"etag", b"").decode() or None

        taggable = (
            status == 200
            and b"no-store" not in header_map.get(b"cache-control", b"")
        )
        if etag is None and taggable:
            etag = generate_etag(body)
            headers.append((b"etag", etag.encode()))

        if (
            status == 200
            and etag is not None
            and if_none_match
            and _etag_matches(if_none_match, etag)
        ):
            kept = [(k, v) for k, v in headers if k in self._KEEP_ON_304]
            kept.append((b"etag", etag.encode()))
            await send({"type": "http.response.start", "status": 304,
                        "headers": kept})
            await send({"type": "http.response.body", "body": b""})
            return

        await send({"type": "http.response.start", "status": status,
                    "headers": headers})
        await send({"type": "http.response.body", "body": body})


#: Alias matching the function-style naming some docs use.
etag_middleware = ETagMiddleware
