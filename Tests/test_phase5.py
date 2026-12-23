"""Phase 5: cache (memory/Redis/decorator/ETag), rate limiting,
observability (request ID, access log, health route)."""

import asyncio
import json
import logging
import sys
import uuid

import pytest

from jsweb import JsWebApp, TestClient
from jsweb.cache import (
    ETagMiddleware,
    MemoryCache,
    RedisCache,
    cache,
    generate_etag,
)
from jsweb.observability import (
    AccessLogMiddleware,
    RequestIDMiddleware,
    add_health_route,
    healthz,
)
from jsweb.params import HTTPException
from jsweb.ratelimit import RateLimitMiddleware, rate_limit
from jsweb.response import JSONResponse


@pytest.fixture()
def app():
    return JsWebApp()


@pytest.fixture()
def client(app):
    return TestClient(app)


# -- MemoryCache -------------------------------------------------------------

async def test_memory_cache_roundtrip_and_delete_clear():
    store = MemoryCache()
    assert await store.get("missing") is None
    assert await store.get("missing", "fallback") == "fallback"
    await store.set("a", {"n": 1})
    assert await store.get("a") == {"n": 1}
    assert "a" in store and len(store) == 1
    assert await store.delete("a") is True
    assert await store.delete("a") is False
    await store.set("b", 2)
    await store.clear()
    assert await store.get("b") is None and len(store) == 0


async def test_memory_cache_ttl_expiry():
    store = MemoryCache(default_ttl=60)
    await store.set("short", 1, ttl=0.05)
    await store.set("forever", 2, ttl=0)
    assert await store.get("short") == 1
    await asyncio.sleep(0.08)
    assert await store.get("short") is None
    assert await store.get("forever") == 2


async def test_memory_cache_default_ttl():
    store = MemoryCache(default_ttl=0.05)
    await store.set("a", 1)
    await asyncio.sleep(0.08)
    assert await store.get("a") is None


async def test_memory_cache_lru_eviction():
    store = MemoryCache(maxsize=2)
    await store.set("a", 1)
    await store.set("b", 2)
    assert await store.get("a") == 1  # refresh a; b is now LRU
    await store.set("c", 3)
    assert await store.get("b") is None
    assert await store.get("a") == 1
    assert await store.get("c") == 3


def test_memory_cache_rejects_bad_maxsize():
    with pytest.raises(ValueError):
        MemoryCache(maxsize=0)


# -- RedisCache ---------------------------------------------------------------

def test_redis_cache_missing_package_error(monkeypatch):
    # Simulate redis being absent even on machines where it is installed.
    monkeypatch.setitem(sys.modules, "redis", None)
    monkeypatch.setitem(sys.modules, "redis.asyncio", None)
    with pytest.raises(ImportError, match=r'jsweb\[cache\]'):
        RedisCache()


class _FakeRedis:
    """Minimal redis.asyncio stand-in: dict + recorded TTLs."""

    def __init__(self):
        self.data = {}
        self.ttls = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, px=None):
        self.data[key] = value
        self.ttls[key] = px
        return True

    async def delete(self, *keys):
        removed = 0
        for key in keys:
            removed += self.data.pop(key, None) is not None
        return removed

    async def flushdb(self):
        self.data.clear()

    async def scan_iter(self, match="*"):
        prefix = match.rstrip("*")
        for key in list(self.data):
            if key.startswith(prefix):
                yield key


async def test_redis_cache_with_fake_client():
    fake = _FakeRedis()
    store = RedisCache(client=fake, key_prefix="app:")
    await store.set("user:1", {"name": "Jones"}, ttl=30)
    assert fake.ttls["app:user:1"] == 30000
    assert await store.get("user:1") == {"name": "Jones"}
    assert await store.get("nope", "fallback") == "fallback"
    fake.data["other"] = '"keep"'
    await store.clear()  # prefix set: only app:* keys go
    assert await store.get("user:1") is None
    assert fake.data == {"other": '"keep"'}
    await store.set("x", 1)
    assert await store.delete("x") is True


# -- @cache decorator: plain functions ----------------------------------------

async def test_cache_decorator_async_function():
    calls = {"n": 0}

    @cache(ttl=60)
    async def double(x, scale=2):
        calls["n"] += 1
        return {"value": x * scale}

    assert await double(3) == {"value": 6}
    assert await double(3) == {"value": 6}
    assert calls["n"] == 1
    assert await double(4) == {"value": 8}
    assert await double(3, scale=10) == {"value": 30}
    assert calls["n"] == 3


async def test_cache_decorator_sync_function_stays_sync():
    calls = {"n": 0}

    @cache(ttl=60)
    def triple(x):
        calls["n"] += 1
        return x * 3

    result = triple(2)
    assert result == 6  # plain value, not a coroutine
    assert triple(2) == 6
    assert calls["n"] == 1


async def test_cache_decorator_mutation_isolation():
    @cache(ttl=60)
    async def payload():
        return {"items": [1]}

    first = await payload()
    first["items"].append(99)
    assert await payload() == {"items": [1]}


async def test_cache_decorator_ttl_expiry():
    calls = {"n": 0}

    @cache(ttl=0.05)
    async def tick():
        calls["n"] += 1
        return calls["n"]

    assert await tick() == 1
    assert await tick() == 1
    await asyncio.sleep(0.08)
    assert await tick() == 2


async def test_cache_decorator_shared_backend_and_prefix():
    backend = MemoryCache()

    @cache(ttl=60, key_prefix="shared", backend=backend)
    async def first(x):
        return x + 1

    @cache(ttl=60, key_prefix="shared", backend=backend)
    async def second(x):  # same prefix+backend+args: hits first's entry
        return x + 100

    assert await first(1) == 2
    assert await second(1) == 2
    assert first.backend is backend


def test_cache_sync_function_with_async_backend_raises():
    with pytest.raises(TypeError, match="async"):
        @cache(backend=RedisCache(client=_FakeRedis()))
        def handler():
            return {}


async def test_cache_decorator_uncacheable_return_passes_through():
    calls = {"n": 0}

    @cache(ttl=60)
    async def make_set():
        calls["n"] += 1
        return {1, 2}

    assert await make_set() == {1, 2}
    assert await make_set() == {1, 2}
    assert calls["n"] == 2  # not JSON-serialisable: never cached


# -- @cache decorator: route handlers ------------------------------------------

def test_cache_handler_dict_return_keyed_by_path_and_query(app, client):
    calls = {"n": 0}

    @app.get("/items/{item_id}")
    @cache(ttl=60)
    async def item(req, item_id):
        calls["n"] += 1
        return {"id": item_id, "q": req.query.get("q"), "calls": calls["n"]}

    r1 = client.get("/items/7?q=a")
    r2 = client.get("/items/7?q=a")
    assert r1.json() == r2.json() == {"id": "7", "q": "a", "calls": 1}
    r3 = client.get("/items/7?q=b")  # different query: fresh call
    assert r3.json()["calls"] == 2
    r4 = client.get("/items/8?q=a")  # different path: fresh call
    assert r4.json()["calls"] == 3


def test_cache_handler_typed_params_signature_preserved(app, client):
    calls = {"n": 0}

    @app.get("/users/{uid}")
    @cache(ttl=60)
    async def user(uid: int, q: str = "x"):
        calls["n"] += 1
        return {"id": uid, "q": q, "calls": calls["n"]}

    assert client.get("/users/42?q=y").json() == {
        "id": 42, "q": "y", "calls": 1}
    assert client.get("/users/42?q=y").json()["calls"] == 1
    assert client.get("/users/42?q=z").json()["calls"] == 2


def test_cache_handler_response_return(app, client):
    calls = {"n": 0}

    @app.get("/made")
    @cache(ttl=60)
    async def made(req):
        calls["n"] += 1
        return JSONResponse({"calls": calls["n"]}, status_code=201,
                            headers={"x-made": "yes"})

    r1 = client.get("/made")
    r2 = client.get("/made")
    assert r1.status_code == r2.status_code == 201
    assert r1.json() == r2.json() == {"calls": 1}
    assert r2.headers["x-made"] == "yes"
    assert calls["n"] == 1


def test_cache_handler_sync_handler(app, client):
    calls = {"n": 0}

    @app.get("/sync")
    @cache(ttl=60)
    def sync_handler(req):
        calls["n"] += 1
        return {"calls": calls["n"]}

    assert client.get("/sync").json() == {"calls": 1}
    assert client.get("/sync").json() == {"calls": 1}


def test_cache_handler_post_never_cached(app, client):
    calls = {"n": 0}

    @app.post("/submit")
    @cache(ttl=60)
    async def submit(req):
        calls["n"] += 1
        return {"calls": calls["n"]}

    headers = {"authorization": "Bearer test"}  # skips cookie CSRF
    assert client.post("/submit", headers=headers).json() == {"calls": 1}
    assert client.post("/submit", headers=headers).json() == {"calls": 2}


# -- ETag ----------------------------------------------------------------------

def test_generate_etag():
    etag = generate_etag(b"hello")
    assert etag.startswith('"') and etag.endswith('"')
    assert etag == generate_etag(b"hello")
    assert etag != generate_etag(b"world")


def test_etag_middleware_304(app, client):
    app.add_middleware(ETagMiddleware)

    @app.get("/doc")
    async def doc(req):
        return {"title": "JsWeb"}

    r1 = client.get("/doc")
    assert r1.status_code == 200
    etag = r1.headers["etag"]
    assert etag == generate_etag(r1.content)

    r2 = client.get("/doc", headers={"if-none-match": etag})
    assert r2.status_code == 304
    assert r2.content == b""
    assert r2.headers["etag"] == etag

    # Weak validator and wildcard also match.
    assert client.get(
        "/doc", headers={"if-none-match": f"W/{etag}"}).status_code == 304
    assert client.get(
        "/doc", headers={"if-none-match": "*"}).status_code == 304

    r3 = client.get("/doc", headers={"if-none-match": '"stale"'})
    assert r3.status_code == 200
    assert r3.json() == {"title": "JsWeb"}


def test_etag_middleware_skips_post(app, client):
    app.add_middleware(ETagMiddleware)

    @app.post("/make")
    async def make(req):
        return {"ok": True}

    r = client.post("/make", headers={"authorization": "Bearer test"})
    assert r.status_code == 200
    assert "etag" not in r.headers


# -- Rate limiting --------------------------------------------------------------

def test_rate_limit_middleware_429_and_headers(app, client):
    app.add_middleware(RateLimitMiddleware, requests=3, window=60)

    @app.get("/ping")
    async def ping(req):
        return {"ok": True}

    remaining = []
    for _ in range(3):
        r = client.get("/ping")
        assert r.status_code == 200
        assert r.headers["x-ratelimit-limit"] == "3"
        assert "x-ratelimit-reset" in r.headers
        remaining.append(r.headers["x-ratelimit-remaining"])
    assert remaining == ["2", "1", "0"]

    r = client.get("/ping")
    assert r.status_code == 429
    assert r.json() == {"detail": "Too Many Requests"}
    assert int(r.headers["retry-after"]) >= 1
    assert r.headers["x-ratelimit-remaining"] == "0"
    assert r.headers["x-ratelimit-limit"] == "3"


def test_rate_limit_middleware_window_reset(app, client):
    app.add_middleware(RateLimitMiddleware, requests=1, window=0.2)

    @app.get("/ping")
    async def ping(req):
        return {"ok": True}

    assert client.get("/ping").status_code == 200
    assert client.get("/ping").status_code == 429
    asyncio.run(asyncio.sleep(0.25))
    assert client.get("/ping").status_code == 200


def test_rate_limit_middleware_key_func(app, client):
    def by_api_key(scope):
        headers = {k.decode(): v.decode() for k, v in scope["headers"]}
        return headers.get("x-api-key", "anon")

    app.add_middleware(RateLimitMiddleware, requests=1, window=60,
                       key_func=by_api_key)

    @app.get("/ping")
    async def ping(req):
        return {"ok": True}

    assert client.get("/ping", headers={"x-api-key": "a"}).status_code == 200
    assert client.get("/ping", headers={"x-api-key": "a"}).status_code == 429
    # A different key has its own bucket.
    assert client.get("/ping", headers={"x-api-key": "b"}).status_code == 200


def test_rate_limit_decorator_on_handler(app, client):
    @app.get("/search")
    @rate_limit(requests=2, window=60)
    async def search(req):
        return {"ok": True}

    assert client.get("/search").status_code == 200
    assert client.get("/search").status_code == 200
    r = client.get("/search")
    assert r.status_code == 429
    assert r.json() == {"detail": "Too Many Requests"}
    assert int(r.headers["retry-after"]) >= 1
    assert r.headers["x-ratelimit-limit"] == "2"


async def test_rate_limit_decorator_plain_function():
    @rate_limit(requests=1, window=60)
    async def limited():
        return "ok"

    assert await limited() == "ok"
    with pytest.raises(HTTPException) as excinfo:
        await limited()
    assert excinfo.value.status_code == 429
    assert excinfo.value.headers["retry-after"]


def test_rate_limit_validation():
    with pytest.raises(ValueError):
        RateLimitMiddleware(app=None, requests=0)
    with pytest.raises(ValueError):
        RateLimitMiddleware(app=None, window=0)


# -- Observability ---------------------------------------------------------------

def test_request_id_generated_and_on_request(app, client):
    app.add_middleware(RequestIDMiddleware)

    @app.get("/who")
    async def who(req):
        return {"request_id": req.request_id}

    r = client.get("/who")
    rid = r.headers["x-request-id"]
    uuid.UUID(rid)  # parses as a UUID
    assert r.json() == {"request_id": rid}


def test_request_id_propagated(app, client):
    app.add_middleware(RequestIDMiddleware)

    @app.get("/who")
    async def who(req):
        return {"request_id": req.request_id}

    r = client.get("/who", headers={"x-request-id": "trace-123.abc"})
    assert r.headers["x-request-id"] == "trace-123.abc"
    assert r.json() == {"request_id": "trace-123.abc"}


def test_request_id_invalid_incoming_replaced(app, client):
    app.add_middleware(RequestIDMiddleware)

    @app.get("/who")
    async def who(req):
        return {"ok": True}

    r = client.get("/who", headers={"x-request-id": "bad id with spaces"})
    assert r.headers["x-request-id"] != "bad id with spaces"
    uuid.UUID(r.headers["x-request-id"])


def test_access_log_json_line(app, client, caplog):
    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(AccessLogMiddleware)

    @app.get("/logged")
    async def logged(req):
        return {"ok": True}

    with caplog.at_level(logging.INFO, logger="jsweb.access"):
        r = client.get("/logged", headers={"x-request-id": "req-42"})
    assert r.status_code == 200
    lines = [rec.message for rec in caplog.records
             if rec.name == "jsweb.access"]
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["method"] == "GET"
    assert entry["path"] == "/logged"
    assert entry["status"] == 200
    assert isinstance(entry["duration_ms"], (int, float))
    assert entry["request_id"] == "req-42"


def test_healthz_and_add_health_route(app, client):
    assert healthz() == {"status": "ok"}
    add_health_route(app)
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_add_health_route_custom_path(app, client):
    add_health_route(app, path="/health")
    assert client.get("/health").json() == {"status": "ok"}


def test_phase5_middleware_stack_together(app, client):
    # Last added runs outermost: RequestID first, then access log
    # (sees 429/304 too), rate limit, ETag innermost.
    app.add_middleware(ETagMiddleware)
    app.add_middleware(RateLimitMiddleware, requests=10, window=60)
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIDMiddleware)

    @app.get("/stack")
    @cache(ttl=60)
    async def stack(req):
        return {"ok": True}

    add_health_route(app)

    r = client.get("/stack")
    assert r.status_code == 200
    assert r.headers["x-request-id"]
    assert r.headers["x-ratelimit-limit"] == "10"
    etag = r.headers["etag"]
    assert client.get(
        "/stack", headers={"if-none-match": etag}).status_code == 304
    assert client.get("/healthz").json() == {"status": "ok"}
