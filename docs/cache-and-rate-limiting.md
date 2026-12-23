# Cache & Rate Limiting

Two built-in tools for load and abuse: response caching with `@cache`, and per-client
rate limiting with `RateLimitMiddleware`.

## Response caching

Decorate a handler with `@cache(ttl=seconds)`; repeat requests within the TTL are
served from cache instead of re-running the handler:

```python
from jsweb import JsWebApp
from jsweb.cache import cache

app = JsWebApp()


@app.get("/expensive")
@cache(ttl=60)
async def expensive():
    return {"result": compute_something_slow()}
```

The cache key includes the route and its parameters, so
`/users/1` and `/users/2` are cached separately:

```python
@app.get("/users/{uid}")
@cache(ttl=30)
async def get_user(uid: int):
    return load_user(uid)
```

!!! warning "Only cache safe, shareable responses"
    Caching is for `GET` responses that are the same for everyone. Never cache
    per-user or authenticated responses with a shared key — one user's data would be
    served to the next requester. If the response depends on the caller, don't cache
    it (or cache inside the handler with a user-scoped key).

### Memory vs Redis backend

The default backend is in-process memory (`MemoryCache`) — zero setup, but each worker
has its own cache and entries vanish on restart. For multiple workers or shared
invalidation, install the Redis extra and configure `RedisCache`:

```bash
pip install "jsweb[cache]"
```

```python
from jsweb.cache import RedisCache, cache

shared = RedisCache("redis://localhost:6379/0", key_prefix="myapp:")


@app.get("/expensive")
@cache(ttl=60, backend=shared)
async def expensive():
    return {"result": compute_something_slow()}
```

The decorator API stays identical; only the storage changes. Pass one shared
`MemoryCache(maxsize=1000)` backend the same way if several handlers should share an
in-process store, and invalidate manually via `await handler.backend.clear()`.

!!! tip "Pick TTLs by staleness tolerance"
    Cache what you can afford to serve stale: reference data (minutes–hours),
    expensive aggregates (seconds–minutes). If correctness must be immediate, don't
    cache — make the handler fast instead, and check the
    [benchmarks](benchmarks.md) for what JsWeb's overhead actually is.

## Rate limiting

`RateLimitMiddleware` caps requests per client in a sliding window; clients over the
limit get `429 Too Many Requests`:

```python
from jsweb import JsWebApp
from jsweb.ratelimit import RateLimitMiddleware

app = JsWebApp()
app.add_middleware(RateLimitMiddleware, requests=100, window=60)  # 100 req / 60 s
```

Tune it to the endpoint mix: strict limits protect login/token endpoints from
credential stuffing, generous limits keep public APIs usable.

```python
# Stricter overall budget for a small API:
app.add_middleware(RateLimitMiddleware, requests=30, window=60)
```

!!! warning "Rate limiting is not authentication"
    It slows abuse; it doesn't stop a distributed attacker and it doesn't replace
    strong passwords, JWT expiry, or a WAF/CDN in front of a public deployment.
    Behind a proxy, make sure client IPs are resolved from trusted forwarded headers
    only — see [Deployment](deployment.md).

!!! note "Multiple workers"
    In-process counters are per worker, so the effective limit is roughly
    `requests × workers`. For an exact global limit, enforce it at the proxy/CDN or
    with a Redis-backed limiter.

## Request IDs (for tracing)

Pair rate limiting with request IDs so abusive or failing requests are traceable in
logs end-to-end:

```python
from jsweb.observability import RequestIDMiddleware

app.add_middleware(RequestIDMiddleware)
```

Each request gets an ID (honouring an incoming `X-Request-ID` when present) that is
echoed on the response and available for log correlation. See
[Middleware](middleware.md).
